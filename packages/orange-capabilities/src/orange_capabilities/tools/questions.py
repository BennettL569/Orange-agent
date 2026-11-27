"""Inbox tool. There is deliberately **no** tool to answer, cancel or ask questions: only the user
answers inbox questions (plan §5.6, R6); the agent may only point the user to them."""

from __future__ import annotations

from typing import Annotated, Any

from orange_core.runtime_api import ToolContext
from pydantic import Field

from orange_capabilities._common import (
    SHORT_CHARS,
    TEXT_CHARS,
    PathScrubber,
    clip,
    enum_value,
    iso,
    prune,
    require,
    services_of,
)

__all__ = ["list_open_questions"]

MAX_LIST = 50
_NOTE = (
    "Only the user can answer these questions, in the inbox (web) or with the CLI. "
    "Never answer them yourself or make up answers; tell the user which ones are waiting."
)


def list_open_questions(
    ctx: ToolContext,
    point_id: str | None = None,
    limit: Annotated[int, Field(ge=1, le=MAX_LIST)] = 20,
) -> dict[str, Any]:
    """Open inbox questions waiting for the user (blocking ones stop work on their point or job).

    Args:
        point_id: Only questions about this research point (e.g. "P0007").
        limit: Maximum number of questions to return.
    """
    services = services_of(ctx)
    questions = require(services, "questions")
    items = questions.list("open", point_id=point_id.strip() if point_id else None)
    limit = max(1, min(limit, MAX_LIST))
    scrub = PathScrubber.for_services(services)
    return {
        "items": [
            scrub.tree(
                prune(
                    {
                        "id": q.id,
                        "text": clip(q.text, TEXT_CHARS),
                        "why": clip(q.why, SHORT_CHARS),
                        "options": [clip(o, 200) for o in q.options[:10]],
                        "category": enum_value(q.category),
                        "blocking": q.blocking,
                        "point_id": q.point_id,
                        "job_id": q.job_id,
                        "asked_by": q.asked_by,
                        "created_at": iso(q.created_at),
                    }
                )
            )
            for q in items[:limit]
        ],
        "total": len(items),
        "blocking": sum(1 for q in items if q.blocking),
        "note": _NOTE,
    }
