"""Knowledge-base tools (plan §5.8: knowledge packs say *what is*; skills say *how*; §D8: ranked search
plus exact search). Both read the indexed text only — a PDF's hidden text never reaches them."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from orange_core.budget import request_metering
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

__all__ = ["grep_knowledge", "search_knowledge"]

MAX_HITS = 8
PASSAGE_CHARS = 800


def _source(hit: Any, kb: Any, scrub: PathScrubber) -> str | None:
    """``<layer>:<path relative to the layer root>`` (project files: relative to the workspace)."""
    layer = enum_value(hit.layer)
    if layer == "session":  # a file attached to this conversation (flat folder in the cache)
        return f"session:{Path(str(hit.source_path)).name}"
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


def _pages(hit: Any) -> str | None:
    if hit.page_start is None:
        return None
    return (
        str(hit.page_start) if hit.page_end in (None, hit.page_start) else f"{hit.page_start}-{hit.page_end}"
    )


async def grep_knowledge(
    ctx: ToolContext,
    text: Annotated[str, Field(min_length=1, max_length=300)],
    case_sensitive: bool = False,
    k: Annotated[int, Field(ge=1, le=20)] = 10,
) -> dict[str, Any]:
    """Find passages of the knowledge base that contain ``text`` exactly (a name, a number, a formula,
    a quotation) — not a ranked search: use search_knowledge for topics. Runs of spaces match any
    whitespace; no wildcards or regular expressions.

    Args:
        text: The exact text to find.
        case_sensitive: Match upper and lower case exactly.
        k: Maximum number of passages.
    """
    services = services_of(ctx)
    kb = optional(services, "kb")
    if kb is None:
        return {"available": False, "items": [], "total": 0}
    scrub = PathScrubber.for_services(services)
    hits = await kb.grep(text, case_sensitive=case_sensitive, limit=max(1, min(k, 20)))
    items = [
        prune(
            {
                "text": clip(hit.text, PASSAGE_CHARS),
                "title": clip(hit.title, 200),
                "heading": clip(" > ".join(hit.heading_path), 200),
                "source": _source(hit, kb, scrub),
                "pages": _pages(hit),
                "pack": hit.pack_id,
                "layer": enum_value(hit.layer),
            }
        )
        for hit in hits
    ]
    return {"available": True, "items": items, "total": len(items), "note": EXTERNAL_NOTE}


async def search_knowledge(
    ctx: ToolContext,
    query: Annotated[str, Field(min_length=1, max_length=1000)],
    k: Annotated[int, Field(ge=1, le=MAX_HITS)] = 5,
) -> dict[str, Any]:
    """Search the knowledge packs and notes of this project, the user and Orange (built-in), the full
    texts of the project's reference library (``references/parsed``) — and the files attached to this
    conversation — nearest layer first. Returns passages with their source.

    Args:
        query: What to look for.
        k: Maximum number of passages.
    """
    services = services_of(ctx)
    kb = optional(services, "kb")
    if kb is None:
        return {"available": False, "items": [], "total": 0}
    scrub = PathScrubber.for_services(services)
    with request_metering(ctx.attribution):
        hits = await kb.search(query, max(1, min(k, MAX_HITS)))
    items = []
    for hit in hits:
        pages = _pages(hit)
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
                    "rerank_score": rnd(getattr(hit, "rerank_score", None), 4),
                }
            )
        )
    return {"available": True, "items": items, "total": len(items), "note": EXTERNAL_NOTE}
