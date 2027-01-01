"""The user's own judgement of research points: whose opinion counts, and the blind rating.

An opinion is used (passed on to the explorers, counted, followed by a rule) only when the user of this project
wrote it:

* not Orange's own actions, and not the ones the user approved in the chat: their words are the model's;
* in an imported project not what was written before the import, until the user says that it is theirs
  (``workspace.judgement_claimed``; the ``authorship`` slice keeps both facts across a rollback).

A folder copied by hand carries no import event, so its earlier opinions cannot be told apart.

A rating is **blind** when it came from the blind card (:func:`blind_ticket`), the user said that they had not seen
Orange's view before, and they had done nothing else with the point (:func:`touched_by_me`). Whatever is missing
makes it "not blind": it is used like any other, but not counted in the table.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from orange_core.events.envelope import Actor
from orange_core.events.slices import StateContainer
from orange_core.points.model import (
    PointRating,
    RatingAnswer,
    ResearchPoint,
    Transition,
    archive_reason_entry,
    done_by_user,
    last_archiving,
)

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_KNOWN_WORK_CHARS",
    "MAX_REASON_CHARS",
    "blind_ticket",
    "has_sentence",
    "is_mine",
    "my_archive_reason",
    "my_rating",
    "my_ratings",
    "touched_by_me",
    "typed_by_a_user",
    "unwanted",
]

#: Longest reason of a rating, which is also how much of any reason the explorers are told.
MAX_REASON_CHARS = 300
MAX_KNOWN_WORK_CHARS = 200


def typed_by_a_user(actor: Actor) -> bool:
    """A user of the project did this and chose the words (``chat``: the user approved a call of the model's)."""
    return actor.kind == "user" and actor.id != "chat"


def is_mine(state: StateContainer, actor: Actor, seq: int) -> bool:
    """Whether what ``actor`` recorded as event ``seq`` is the opinion of the user of this project."""
    authorship = state["authorship"]
    return typed_by_a_user(actor) and (seq > authorship.imported_seq or authorship.claimed is True)


def my_archive_reason(state: StateContainer, point: ResearchPoint) -> Transition | None:
    """The history entry with the reason the user typed for archiving ``point`` (``None``: there is none)."""
    entry = archive_reason_entry(point)
    return entry if entry is not None and is_mine(state, entry.actor, entry.seq or 0) else None


def my_ratings(state: StateContainer, point: ResearchPoint) -> list[PointRating]:
    """The user's own ratings of ``point``, oldest first."""
    return [r for r in point.ratings if is_mine(state, r.actor, r.seq)]


def my_rating(state: StateContainer, point: ResearchPoint) -> PointRating | None:
    """The user's present answer about ``point``."""
    return next(reversed(my_ratings(state, point)), None)


def has_sentence(state: StateContainer, point: ResearchPoint) -> bool:
    """Whether the user has said something about ``point`` that can be passed on (an answer alone is nothing)."""
    rating = my_rating(state, point)
    return bool(rating and (rating.reason or rating.known_work)) or my_archive_reason(state, point) is not None


def unwanted(state: StateContainer, point: ResearchPoint) -> bool:
    """``point`` is archived and the user is against it: archived by a user ("never suggest again" counts), or
    rated "not worth it". With ``negative_memory`` reworded versions of the idea are kept away too."""
    if not point.is_archived:
        return False
    rating = my_rating(state, point)
    return done_by_user(last_archiving(point)) or bool(rating and rating.answer is RatingAnswer.NOT_WORTH)


def blind_ticket(workspace_id: str, pid: str, digest: str) -> str:
    """What the blind card of ``pid`` carries and a blind answer sends back. No secret: it shows that the
    client went through the blind card, and with which text."""
    return hashlib.sha256(f"blind:{workspace_id}:{pid}:{digest}".encode()).hexdigest()[:16]


def touched_by_me(ws: Workspace) -> set[str]:
    """Research points the user has done something with (rated, skipped, pinned, edited, archived …)."""
    state = ws.state
    return {
        event.subject
        for event in ws.events.effective_events()
        if event.subject and event.type.startswith("point.") and is_mine(state, event.actor, event.seq)
    }
