"""The few explore-pipeline helpers the evals reuse, in one place.

The evals feed the LLM steps exactly what the verify pipeline feeds them (same card / works text,
same novelty anchors, same constraints, same sanitising of the critic's output) and retrieve literature
with the verify pipeline's own lookup (:func:`verify_literature`: its queries, any-term query, citation
expansion and local re-ranking). Those helpers are public in :mod:`orange_core.explore.pipelines`
(``card_text``, ``works_text``, ``work_summary``, ``n_anchors``, ``common_settings``, ``verify_queries``,
``verify_literature``; the former private names are kept there as aliases). If one disappears, the
local copy below keeps the evals running and ``uses_fallback`` tells the report.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from orange_core.explore import pipelines as _p
from orange_core.literature import build_queries, cheap_novelty_candidates
from orange_core.points.scoring import ANCHORS
from orange_core.shared_types import Dimension

__all__ = [
    "CARD_PER_QUERY",
    "CARD_WORKS",
    "METERED_SEARCHES",
    "VERIFY_WORKS",
    "card_text",
    "constraints_text",
    "idea_vocabulary",
    "n_anchors",
    "sanitize_screen",
    "uses_fallback",
    "verify_literature",
    "verify_queries",
    "work_summary",
    "works_text",
]

uses_fallback: list[str] = []

VERIFY_WORKS: int = int(getattr(_p, "VERIFY_WORKS", 15))
CARD_WORKS: int = int(getattr(_p, "CARD_WORKS", 10))
#: Searches per literature lookup sent to credit-metered services (OpenAlex), as in the pipeline.
METERED_SEARCHES: int = int(getattr(_p, "METERED_SEARCHES", 2))
#: Works each source returns per query of a verification lookup, as in the pipeline.
CARD_PER_QUERY: int = int(getattr(_p, "CARD_PER_QUERY", 5))


def _get(name: str) -> Any:
    """The public helper ``name`` of the pipeline module (or its former private ``_name``)."""
    fn = getattr(_p, name, None) or getattr(_p, f"_{name}", None)
    if fn is None and name not in uses_fallback:
        uses_fallback.append(name)
    return fn


def card_text(card: dict[str, Any]) -> str:
    fn = _get("card_text")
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
    fn = _get("work_summary")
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
    fn = _get("works_text")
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
    fn = _get("n_anchors")
    if fn is not None:
        return str(fn())
    return "\n".join(f"- {i}: {text}" for i, text in enumerate(ANCHORS[Dimension.N]))


def constraints_text(services: Any) -> str:
    fn = _get("common_settings")
    if fn is not None:
        return str(fn(services, None)["constraints"])
    cfg = services.workspace.config
    return (
        f"Minimal verification experiment limits: at most {cfg.mve.wall_clock_hours:g} h wall-clock, "
        f"{cfg.mve.gpu_hours:g} GPU-hours; public data subsets or synthetic data only."
    )


def verify_queries(card: dict[str, Any]) -> list[str]:
    """The literature queries the verify pipeline sends for a point card (no explorer queries, no
    known closest works for an eval item)."""
    fn = _get("verify_queries")
    if fn is not None:
        return list(fn(card))
    return list(
        build_queries(
            title=card.get("title"),
            problem=card.get("problem"),
            method=card.get("method"),
            claimed_delta=card.get("claimed_delta"),
        ).queries
    )


def idea_vocabulary(card: dict[str, Any]) -> frozenset[str]:
    """Every term the verify lookup's local ordering of ``card`` can match: what the abstract profiles of
    a novelty fixture keep (``httpfixtures.ProfileSpec``). No local copy: without it a fixture cannot
    be built that replays the ordering, so a missing helper fails loudly."""
    fn = _get("idea_vocabulary")
    if fn is None:
        raise RuntimeError("orange_core.explore.pipelines.idea_vocabulary is missing")
    return frozenset(fn(card))


async def verify_literature(
    service: Any, card: dict[str, Any], *, limit: int, per_query: int, seed_filter: Any = None
) -> Any:
    """The verify pipeline's literature lookup of a card (``NoveltyCandidates``; ``seed_filter``: which
    works may seed its citation stage, novelty-fresh only)."""
    fn = _get("verify_literature")
    if fn is not None:
        extra = {"seed_filter": seed_filter} if seed_filter is not None else {}
        return await fn(service, card, limit=limit, per_query=per_query, **extra)
    return await cheap_novelty_candidates(
        service, verify_queries(card), per_query=per_query, limit=limit, metered_searches=METERED_SEARCHES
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
