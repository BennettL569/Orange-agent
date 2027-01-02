"""Errors of figures and tables made from the ledger (messages in ``errors.results.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, ValidationFailed

__all__ = [
    "AmbiguousValues",
    "ChartNotRedrawn",
    "ChartTooNarrow",
    "FigureExists",
    "FigureNotFound",
    "MetricNotFound",
    "NoPreview",
    "NoValues",
    "ResultsInvalid",
    "TableExists",
    "TableNotFound",
    "TableValueNotInPaper",
]


class ResultsInvalid(ValidationFailed):
    """A field of a chart, table or figure request cannot be used (``details.field``, ``details.reason``:
    ``pattern``, ``count``, ``non_ascii``, ``x``, ``extension``, ``link``, ``outside``, ``not_found``,
    ``not_a_file`` …)."""

    code = "results.invalid"


class MetricNotFound(ValidationFailed):
    """No selected run has a ledger value of this metric (``details.metric``, ``details.split``)."""

    code = "results.metric_not_found"


class NoValues(ValidationFailed):
    """The selection holds no ledger value (no citable run has the metrics)."""

    code = "results.no_values"


class AmbiguousValues(ValidationFailed):
    """A run has values of the metric for several splits and no split was chosen (``details.run``,
    ``details.metric``, ``details.splits`` (a list), ``details.split_names`` (the same, joined))."""

    code = "results.ambiguous_values"


class ChartTooNarrow(ValidationFailed):
    """The runs and names of a chart do not fit into its width (``details.width``, ``details.min``: mm)."""

    code = "results.chart_too_narrow"


class ChartNotRedrawn(ConflictError):
    """``details.name`` is no Orange chart, its file was changed since Orange drew it, or a value or run it
    shows is void or gone: it cannot be drawn again as it is."""

    code = "results.chart_not_redrawn"


class FigureExists(ConflictError):
    """``results/figures/<name>`` exists (``details.reason``: ``exists`` — pass ``overwrite``; ``not_orange``
    — not an Orange chart, never overwritten; ``orange_chart`` — an Orange chart, generate it again instead
    of registering it)."""

    code = "results.figure_exists"


class TableExists(ConflictError):
    """``results/tables/<name>.tex`` (or the paper's copy) exists (``details.reason`` as for figures)."""

    code = "results.table_exists"


class FigureNotFound(NotFoundError):
    code = "results.figure_not_found"


class TableNotFound(NotFoundError):
    code = "results.table_not_found"


class NoPreview(NotFoundError):
    """The figure has no preview the browser can show (a PDF that is not an Orange chart)."""

    code = "results.no_preview"


class TableValueNotInPaper(ValidationFailed):
    """Values of the table are not values of the paper (``details.paper``, ``details.keys``, ``details.count``):
    link the runs to the paper and mark them for paper first."""

    code = "results.table_value_not_in_paper"
