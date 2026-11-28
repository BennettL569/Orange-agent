"""The few explore-pipeline helpers the evals reuse, in one place.

The evals feed the LLM steps exactly what the verify pipeline feeds them (same card / works text,
same novelty anchors, same constraints, same sanitising of the critic's output). Those helpers are
module-private in :mod:`orange_core.explore.pipelines`; if one is renamed there, the local copy below
keeps the evals running and ``uses_fallback`` tells the report.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from orange_core.explore import pipelines as _p
from orange_core.points.scoring import ANCHORS
from orange_core.shared_types import Dimension

__all__ = [
    "CARD_WORKS",
    "VERIFY_WORKS",
    "card_text",
    "constraints_text",
    "n_anchors",
    "sanitize_screen",
    "uses_fallback",
    "work_summary",
    "works_text",
]

uses_fallback: list[str] = []

VERIFY_WORKS: int = int(getattr(_p, "VERIFY_WORKS", 15))
CARD_WORKS: int = int(getattr(_p, "CARD_WORKS", 10))


def _get(name: str) -> Any:
    fn = getattr(_p, name, None)
    if fn is None and name not in uses_fallback:
        uses_fallback.append(name)
    return fn


def card_text(card: dict[str, Any]) -> str:
    fn = _get("_card_text")
    if fn is not None:
        return str(fn(card))
    parts = [
        ("Title", card.get("title")),
        ("Problem", card.get("problem")),
        ("Hypothesis", card.get("hypothesis")),
        ("Motivation", card.get("motivation")),
        ("Method", card.get("method")),
        ("Datasets", ", ".join(card.get("datasets") or [])),
        ("Claimed delta", card.get("claimed_delta")),
        ("Validation idea", card.get("validation_idea")),
        ("Risks", "; ".join(card.get("risks") or [])),
    ]
    return "\n".join(f"{label}: {value}" for label, value in parts if value)


def work_summary(work: Any) -> dict[str, Any]:
    fn = _get("_work_summary")
    if fn is not None:
        return dict(fn(work))
    return {
        "key": work.key,
        "title": work.title,
        "year": work.year,
        "venue": work.venue,
        "cited_by": work.cited_by,
        "url": work.url,
        "abstract": (work.abstract or "")[:400],
    }


def works_text(works: Sequence[dict[str, Any]]) -> str:
    fn = _get("_works_text")
    if fn is not None:
        return str(fn(works))
    if not works:
        return "No works were retrieved."
    lines = []
    for w in works:
        meta = ", ".join(str(x) for x in (w.get("year"), w.get("venue")) if x)
        line = f"[{w['key']}] {w.get('title', '')}" + (f" ({meta})" if meta else "")
        if w.get("abstract"):
            line += f"\n    {w['abstract']}"
        lines.append(line)
    return "\n".join(lines)


def n_anchors() -> str:
    fn = _get("_n_anchors")
    if fn is not None:
        return str(fn())
    return "\n".join(f"- {i}: {text}" for i, text in enumerate(ANCHORS[Dimension.N]))


def constraints_text(services: Any) -> str:
    fn = _get("_common_settings")
    if fn is not None:
        return str(fn(services, None)["constraints"])
    cfg = services.workspace.config
    return (
        f"Minimal verification experiment limits: at most {cfg.mve.wall_clock_hours:g} h wall-clock, "
        f"{cfg.mve.gpu_hours:g} GPU-hours; public data subsets or synthetic data only."
    )


def sanitize_screen(output: dict[str, Any], allowed: set[str]) -> tuple[dict[str, Any], list[str]]:
    fn = _get("sanitize_screen")
    if fn is not None:
        return fn(output, allowed)  # type: ignore[no-any-return]
    refuted = output.get("refuted_by")
    refuted = refuted if refuted in allowed else None
    closest = [c for c in output.get("closest") or [] if c.get("key") in allowed]
    n = 0 if refuted else int(output.get("n_score", 0))
    return {
        "n_score": n,
        "refuted_by": refuted,
        "closest": closest,
        "rationale": output.get("rationale", ""),
    }, []
