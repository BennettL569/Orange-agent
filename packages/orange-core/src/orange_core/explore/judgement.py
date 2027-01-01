"""What the user thinks of earlier research points, and how the explorers hear it.

:func:`researcher_notes` turns the reasons the user typed into the text of the ``researcher_notes`` block of
the explorer prompts: one line per sentence, newest first. It is pure over the projected state, so the text a
client shows (``GET …/judgement``, ``orange point judgement``) is the text a round sends at that moment.

The text is data, never instructions: every part has a fixed length and stands on one line, without invisible
characters, tag-like sequences or straight quotes, and the prompts declare it as opinions. Only the explorers
get it. The judges, the novelty critic and the reviewers never do: scores must not follow the user's opinion.

Whether anything is passed on at all: ``[explore] use_my_reasons`` of the project **and** the exploration's own
``use_my_reasons`` (set by the client that showed the text before the start, ``pipelines._notes_for_round``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.events.envelope import Actor, NewEvent
from orange_core.events.slices import StateContainer
from orange_core.pdftext.chars import sanitize_text
from orange_core.points.model import ResearchPoint, archive_reason_entry
from orange_core.points.ratings import my_archive_reason, typed_by_a_user
from orange_core.prompts import fence
from orange_core.workspace import Workspace

__all__ = [
    "MAX_NOTE_AGE",
    "MAX_NOTE_LINES",
    "MAX_REASON_CHARS",
    "ImportedOpinions",
    "JudgementView",
    "NoteLine",
    "Notes",
    "claim",
    "imported_opinions",
    "judgement_view",
    "researcher_notes",
]

#: The two limits of the text: the newest lines, and nothing older.
MAX_NOTE_LINES = 15
MAX_NOTE_AGE = timedelta(days=365)
#: Length of the parts (characters); a cut ends with `` …``.
MAX_REASON_CHARS = 300
_TITLE_CHARS = 100
_HYPOTHESIS_CHARS = 120
#: Ideas named in one line, and the length of their titles there.
_GROUP_TITLES = 5
_GROUP_TITLE_CHARS = 60
#: Every opening angle bracket but the sign of a comparison (``< 5 %``, ``<= 3``): no tag starts like that.
_TAG_START_RE = re.compile(r"[<＜﹤](?!\s*[-+=.\d])")


class NoteLine(BaseModel):
    """One line of the text and the research points it speaks of (several with the same reason share one)."""

    text: str
    ids: list[str]


class Notes(BaseModel):
    """The text passed on (``lines``), for how many research points, and how many lines the limits left out."""

    lines: list[NoteLine] = Field(default_factory=list)
    count: int = 0
    left_out: int = 0

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def ids(self) -> list[str]:
        return [pid for line in self.lines for pid in line.ids]


class ImportedOpinions(BaseModel):
    """Opinions typed in an imported project before the import: not used until the user says whose they are."""

    reasons: int
    """Archived research points with such a reason."""
    mine: bool | None = None
    """The user's answer (``None``: not answered)."""


class JudgementView(BaseModel):
    """``GET …/judgement``: what the explorers of the next exploration are told, and what is held back."""

    enabled: bool
    """``[explore] use_my_reasons``. Off: ``passed_on`` is what would be passed on."""
    passed_on: Notes
    withheld: list[NoteLine]
    """Lines the user does not want passed on ("do not pass on"); the sentences stay in the project."""
    imported: ImportedOpinions | None = None


@dataclass(frozen=True)
class _Note:
    point: ResearchPoint
    label: str
    reason: str
    seq: int
    ts: datetime


def _part(text: str, limit: int) -> str:
    """One part of a line: a single line of visible text that cannot close a quote or a prompt block."""
    clean = fence(" ".join(sanitize_text(text).split()).replace('"', "'"), empty="")
    clean = _TAG_START_RE.sub("‹", clean)
    return clean if len(clean) <= limit else clean[:limit].rstrip() + " …"


def _notes(state: StateContainer, *, withheld: bool) -> list[_Note]:
    """The user's newest sentence about each point that has one, newest first."""
    out = []
    for point in list(state["points"].values()):
        entry = my_archive_reason(state, point)
        if entry is None or point.note_withheld != withheld:
            continue
        if reason := _part(entry.reason or "", MAX_REASON_CHARS):
            out.append(_Note(point, "archived by the researcher", reason, entry.seq or 0, entry.ts))
    return sorted(out, key=lambda n: n.seq, reverse=True)


def _line(notes: list[_Note]) -> NoteLine:
    first = notes[0]
    if len(notes) == 1:
        parts = (_part(first.point.title, _TITLE_CHARS), _part(first.point.hypothesis, _HYPOTHESIS_CHARS))
        head = f'{first.point.id} "{" — ".join(p for p in parts if p)}"'
    else:
        named = [f'{n.point.id} "{_part(n.point.title, _GROUP_TITLE_CHARS)}"' for n in notes[:_GROUP_TITLES]]
        more = [f"and {len(notes) - _GROUP_TITLES} more"] if len(notes) > _GROUP_TITLES else []
        head = f"{len(notes)} ideas: {'; '.join([*named, *more])}"
    return NoteLine(
        text=f'- {head} | {first.label} | why: "{first.reason}"', ids=[n.point.id for n in notes]
    )


def _lines(notes: Iterable[_Note]) -> list[NoteLine]:
    """Points with the same label and the same reason share a line, at the place of their newest."""
    groups: dict[tuple[str, str], list[_Note]] = {}
    for note in notes:
        groups.setdefault((note.label, note.reason.casefold()), []).append(note)
    return [_line(group) for group in groups.values()]


def researcher_notes(state: StateContainer, now: datetime) -> Notes:
    """The user's opinions about earlier research points as the explorers are told them: the newest
    :data:`MAX_NOTE_LINES` lines of the last 12 months, and no other limit."""
    notes = _notes(state, withheld=False)
    fresh = _lines(n for n in notes if now - n.ts <= MAX_NOTE_AGE)
    old = _lines(n for n in notes if now - n.ts > MAX_NOTE_AGE)
    lines = fresh[:MAX_NOTE_LINES]
    return Notes(
        lines=lines,
        count=sum(len(line.ids) for line in lines),
        left_out=len(fresh) - len(lines) + len(old),
    )


def imported_opinions(state: StateContainer) -> ImportedOpinions | None:
    """The opinions from before the last import (``None``: there are none, or the project was not imported)."""
    authorship = state["authorship"]
    entries = [archive_reason_entry(point) for point in list(state["points"].values())]
    reasons = sum(
        e is not None and typed_by_a_user(e.actor) and (e.seq or 0) <= authorship.imported_seq for e in entries
    )
    return ImportedOpinions(reasons=reasons, mine=authorship.claimed) if reasons else None


def claim(ws: Workspace, mine: bool, *, actor: Actor | None = None) -> None:
    """Record whose the opinions from before the import are. The answer can be changed; without an import
    there is nothing to answer and nothing is written."""
    with ws.transaction():
        authorship = ws.state["authorship"]
        if authorship.imported_seq and authorship.claimed is not mine:
            ws.commit(
                NewEvent(
                    type="workspace.judgement_claimed",
                    actor=actor or Actor.user(),
                    subject=ws.id,
                    data={"mine": mine},
                )
            )


def judgement_view(ws: Workspace, now: datetime | None = None) -> JudgementView:
    return JudgementView(
        enabled=ws.config.explore.use_my_reasons,
        passed_on=researcher_notes(ws.state, now or utcnow()),
        withheld=_lines(_notes(ws.state, withheld=True)),
        imported=imported_opinions(ws.state),
    )
