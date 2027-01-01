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
from typing import TYPE_CHECKING, Literal

from orange_core.events.envelope import Actor
from orange_core.events.slices import StateContainer
from orange_core.jobs import JobKind
from orange_core.points.events import CONCLUDED
from orange_core.points.model import (
    PointRating,
    RatingAnswer,
    ResearchPoint,
    Transition,
    archive_reason_entry,
    done_by_user,
    last_archiving,
)
from orange_core.points.states import PointStatus

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_KNOWN_WORK_CHARS",
    "MAX_REASON_CHARS",
    "blind_ticket",
    "held_back",
    "is_mine",
    "my_archive_reason",
    "my_rating",
    "my_ratings",
    "my_sentence",
    "my_words",
    "note_source",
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


def my_sentence(state: StateContainer, point: ResearchPoint) -> PointRating | Transition | None:
    """The newer one of the reason of the user's present rating and their reason for archiving ``point``."""
    entries = (my_rating(state, point), my_archive_reason(state, point))
    return max((e for e in entries if e and e.reason), key=lambda e: e.seq or 0, default=None)


def note_source(state: StateContainer, point: ResearchPoint) -> Literal["rating", "archive"] | None:
    """Where the user typed their present sentence about ``point`` (:func:`my_sentence`); without one, where they
    named a work (``None``: they have written nothing about it)."""
    if sentence := my_sentence(state, point):
        return "rating" if isinstance(sentence, PointRating) else "archive"
    rating = my_rating(state, point)
    return "rating" if rating and rating.known_work else None


def my_words(state: StateContainer, point: ResearchPoint) -> list[str]:
    """What can be passed on about ``point``: the user's present sentence and the work they named in their
    present rating (an answer alone is nothing)."""
    rating, sentence = my_rating(state, point), my_sentence(state, point)
    return [text for text in (sentence and sentence.reason, rating and rating.known_work) if text]


def held_back(state: StateContainer, point: ResearchPoint) -> bool:
    """Whether the user's present words about ``point`` are not passed on: they said "do not pass on", and one of
    these words was there already then. So a new sentence is passed on, and what was held back never is again
    (kept next to a new word, typed once more, or back after a newer sentence was removed) until they say so."""
    hold = point.held_back
    if hold is None or not is_mine(state, hold.actor, hold.seq):
        return False
    then = [text for r in point.ratings if r.seq <= hold.seq for text in (r.reason, r.known_work)]
    then += [h.reason for h in point.history if h.to is PointStatus.ARCHIVED and (h.seq or 0) <= hold.seq]

    def same(text: str) -> str:
        return " ".join(text.split()).casefold()[:MAX_REASON_CHARS]

    return not {same(text) for text in then if text}.isdisjoint(map(same, my_words(state, point)))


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
    """Research points the user has done something with (rated, skipped, pinned, edited, archived …), a verification
    or revision they started included: its job changes the point in Orange's name. A conclusion
    that Orange computes anew (``point.concluded``) is none of it, also when a setting of the user's caused it:
    a new target would end the blind set of every point."""
    state = ws.state
    touched: set[str] = set()
    for event in ws.events.effective_events():
        if event.type.startswith("point.") and event.type != CONCLUDED:
            pids = [event.subject] if event.subject else []
        elif event.type == "job.created" and event.data.get("kind") == JobKind.VERIFY:
            # ``via``: one that Orange starts after an answer in the inbox has a user as its actor too
            by_user = (event.data.get("delegation") or {}).get("via") == "user"
            pids = (event.data.get("params") or {}).get("point_ids", []) if by_user else []
        else:
            continue
        if pids and is_mine(state, event.actor, event.seq):
            touched.update(pids)
    return touched
