"""Experiments, runs and the evidence ledger (plan §5.1 ``experiments/`` + ``results/``, §5.10).

* :mod:`~orange_core.experiments.events` — slice ``experiments`` (``experiment.created``,
  ``run.imported``, ``run.marked``);
* :mod:`~orange_core.experiments.service` — :class:`ExperimentService` (import, marks, ledger);
* :mod:`~orange_core.experiments.importer` — reading a folder of results computed elsewhere;
* :mod:`~orange_core.experiments.curves` — metric curves of one run (read-only);
* :mod:`~orange_core.experiments.ledger` — ``results/ledger.jsonl`` (append-only).

Runs are recorded in ``run.json`` (:class:`orange_core.compute.RunRecord`).
"""

from __future__ import annotations

from orange_core.experiments.curves import read_curves
from orange_core.experiments.errors import (
    ExperimentNotFound,
    ExperimentPointMismatch,
    ExperimentPointNotFound,
    InvalidRunMark,
    LedgerUnreadable,
    RunAlreadyImported,
    RunImportInvalid,
    RunImportPathInvalid,
    RunImportStorageFailed,
    RunImportSymlinkEscape,
    RunImportTooLarge,
    RunNotCitable,
    RunNotFound,
    RunVoidFinal,
    RunVoidReasonRequired,
)
from orange_core.experiments.importer import ImportLimits
from orange_core.experiments.ledger import append_entries, read_ledger
from orange_core.experiments.model import (
    EXPERIMENT_PREFIX,
    LEDGER_VERSION,
    RUN_PREFIX,
    Experiment,
    LedgerEntry,
    LedgerSource,
    RunMark,
    RunSummary,
)
from orange_core.experiments.service import ExperimentService, ImportOutcome, normalize_display_id

__all__ = [
    "EXPERIMENT_PREFIX",
    "LEDGER_VERSION",
    "RUN_PREFIX",
    "Experiment",
    "ExperimentNotFound",
    "ExperimentPointMismatch",
    "ExperimentPointNotFound",
    "ExperimentService",
    "ImportLimits",
    "ImportOutcome",
    "InvalidRunMark",
    "LedgerEntry",
    "LedgerSource",
    "LedgerUnreadable",
    "RunAlreadyImported",
    "RunImportInvalid",
    "RunImportPathInvalid",
    "RunImportStorageFailed",
    "RunImportSymlinkEscape",
    "RunImportTooLarge",
    "RunMark",
    "RunNotCitable",
    "RunNotFound",
    "RunSummary",
    "RunVoidFinal",
    "RunVoidReasonRequired",
    "append_entries",
    "normalize_display_id",
    "read_curves",
    "read_ledger",
]
