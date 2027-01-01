"""Whose opinion a recorded action is: what counts as the user's own judgement.

An opinion is used (passed on to the explorers, later counted) only when the user of this project wrote it:

* not Orange's own actions, and not the ones the user approved in the chat: their words are the model's;
* in an imported project not what was written before the import, until the user says that it is theirs
  (``workspace.judgement_claimed``; the ``authorship`` slice keeps both facts across a rollback).

A folder copied by hand carries no import event, so its earlier opinions cannot be told apart.
"""

from __future__ import annotations

from orange_core.events.envelope import Actor
from orange_core.events.slices import StateContainer
from orange_core.points.model import ResearchPoint, Transition, archive_reason_entry

__all__ = ["is_mine", "my_archive_reason", "typed_by_a_user"]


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
