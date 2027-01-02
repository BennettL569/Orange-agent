"""Which modules register projection slices, and how to import them.

Domain areas are developed in parallel; a slice module that does not exist yet is skipped. Any
*other* import failure (a bug inside an existing module, a missing third-party dependency) is
re-raised — hiding it would silently drop part of the projected state.
"""

from __future__ import annotations

import importlib
import logging

__all__ = ["FOUNDATION_MODULE", "SLICE_MODULES", "load_all_slices"]

log = logging.getLogger(__name__)

FOUNDATION_MODULE = "orange_core.events.foundation"

SLICE_MODULES: list[str] = [
    "orange_core.points.events",
    "orange_core.questions.events",
    "orange_core.budget.events",
    "orange_core.explore.events",
    "orange_core.venues.events",
    "orange_core.kb.events",
    "orange_core.experiments.events",
    "orange_core.plans.events",
    "orange_core.papers.events",
    "orange_core.references.events",
    "orange_core.datasets.events",
]


def _is_missing_module(module: str, exc: ModuleNotFoundError) -> bool:
    """True when ``exc`` says ``module`` itself (or one of its parent packages) does not exist."""
    missing = exc.name
    if not missing:
        return False
    return module == missing or module.startswith(missing + ".")


def load_all_slices(modules: list[str] | None = None) -> list[str]:
    """Import the foundation slices and every module in ``modules`` (default :data:`SLICE_MODULES`).

    Returns the names of the modules that were imported (foundation included).
    """
    importlib.import_module(FOUNDATION_MODULE)
    loaded = [FOUNDATION_MODULE]
    for name in SLICE_MODULES if modules is None else modules:
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if _is_missing_module(name, exc):
                log.debug("slice module %s not present; skipping", name)
                continue
            raise
        loaded.append(name)
    return loaded
