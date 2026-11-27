"""Knowledge-base tool (plan §5.8: knowledge packs say *what is*; skills say *how*)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from orange_core.runtime_api import ToolContext
from pydantic import Field

from orange_capabilities._common import (
    EXTERNAL_NOTE,
    PathScrubber,
    clip,
    enum_value,
    optional,
    prune,
    rnd,
    services_of,
)

__all__ = ["search_knowledge"]

MAX_HITS = 8
PASSAGE_CHARS = 800


def _source(hit: Any, kb: Any, scrub: PathScrubber) -> str | None:
    """``<layer>:<path relative to the layer root>`` (project files: relative to the workspace)."""
    layer = enum_value(hit.layer)
    rel = scrub.relative(hit.source_path)
    if rel is not None:
        return rel
    try:
        root = kb.layer_root(hit.layer)
    except Exception:  # pragma: no cover - layer unavailable
        root = None
    if root is not None:
        try:
            return f"{layer}:{Path(hit.source_path).resolve().relative_to(Path(root).resolve()).as_posix()}"
        except (ValueError, OSError):
            pass
    return f"{layer}:{Path(str(hit.source_path)).name}"


async def search_knowledge(
    ctx: ToolContext,
    query: Annotated[str, Field(min_length=1, max_length=1000)],
    k: Annotated[int, Field(ge=1, le=MAX_HITS)] = 5,
) -> dict[str, Any]:
    """Search the knowledge packs and notes of this project, the user and Orange (built-in), nearest
    layer first. Returns passages with their source.

    Args:
        query: What to look for.
        k: Maximum number of passages.
    """
    services = services_of(ctx)
    kb = optional(services, "kb")
    if kb is None:
        return {"available": False, "items": [], "total": 0}
    scrub = PathScrubber.for_services(services)
    hits = await kb.search(query, max(1, min(k, MAX_HITS)))
    items = []
    for hit in hits:
        pages = None
        if hit.page_start is not None:
            pages = (
                str(hit.page_start)
                if hit.page_end in (None, hit.page_start)
                else f"{hit.page_start}-{hit.page_end}"
            )
        items.append(
            prune(
                {
                    "text": clip(hit.text, PASSAGE_CHARS),
                    "title": clip(hit.title, 200),
                    "heading": clip(" > ".join(hit.heading_path), 200),
                    "source": _source(hit, kb, scrub),
                    "pages": pages,
                    "pack": hit.pack_id,
                    "layer": enum_value(hit.layer),
                    "score": rnd(hit.score, 4),
                }
            )
        )
    return {"available": True, "items": items, "total": len(items), "note": EXTERNAL_NOTE}
