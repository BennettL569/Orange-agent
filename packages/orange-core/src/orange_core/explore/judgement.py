"""What the user thinks of earlier research points: how the explorers hear it, and how Orange asks for it.

:func:`researcher_notes` turns what the user wrote about points (the reason of a rating, a work named there, the
reason for archiving) into the text of the ``researcher_notes`` block of
the explorer prompts: one line per sentence, newest first. It is pure over the projected state, so the text a
client shows (``GET …/judgement``, ``orange point judgement``) is the text a round sends at that moment.

The text is data, never instructions: every part has a fixed length and stands on one line, without invisible
characters, tag-like sequences or straight quotes, and the prompts declare it as opinions. Only the explorers
get it. The judges, the novelty critic and the reviewers never do: scores must not follow the user's opinion.

Whether anything is passed on at all: ``[explore] use_my_reasons`` of the project **and** the exploration's own
``use_my_reasons`` (set by the client that showed the text before the start, ``pipelines._notes_for_round``).

**Blind rating.** :func:`next_to_rate` offers the points of the latest finished exploration that brought new ones,
at most :data:`RATING_SET` of them, one at a time and in an order that has nothing to do with Orange's. :class:`BlindCard` is
what a colleague would see and holds nothing else. :func:`judgement_table` counts the blind answers next to
Orange's conclusions. Nothing about a set is stored: it follows from the state and the log. Which points the web
interface has shown with their score is kept outside the project (:mod:`orange_core.explore.scores_seen`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.clock import utcnow
from orange_core.events.envelope import Actor, NewEvent
from orange_core.events.slices import StateContainer
from orange_core.explore.jobs import TERMINAL_STATES
from orange_core.explore.report import collect_job_points
from orange_core.explore.scores_seen import ScoreSeen, score_seen
from orange_core.jobs import JobKind
from orange_core.pdftext.chars import sanitize_text
from orange_core.points.events import ARCHIVED, RATED, RATING_SKIPPED
from orange_core.points.model import (
    PointRating,
    RatedIdea,
    RatedView,
    RatingAnswer,
    ReasoningCheck,
    ResearchPoint,
    archive_reason_entry,
    card_digest,
    last_archiving,
)
from orange_core.points.ratings import (
    MAX_REASON_CHARS,
    blind_ticket,
    held_back,
    is_mine,
    my_archive_reason,
    my_rating,
    my_ratings,
    my_sentence,
    note_source,
    touched_by_me,
    typed_by_a_user,
)
from orange_core.points.scoring import RUBRIC_VERSION
from orange_core.points.service import PointNotFound, PointService, project_target
from orange_core.points.states import PointStatus
from orange_core.prompts import fence
from orange_core.shared_types import Conclusion, Origin, WorkRef
from orange_core.workspace import Workspace

__all__ = [
    "MAX_NOTE_AGE",
    "MAX_NOTE_LINES",
    "MAX_REASON_CHARS",
    "RATING_SET",
    "BlindCard",
    "BlindWork",
    "ImportedOpinions",
    "JudgementTable",
    "JudgementView",
    "MyRating",
    "NextToRate",
    "NoteLine",
    "Notes",
    "OpenDefect",
    "OrangeView",
    "claim",
    "imported_opinions",
    "judgement_table",
    "judgement_view",
    "next_to_rate",
    "orange_view",
    "plain_line",
    "researcher_notes",
    "skip_rating",
]

#: The two limits of the text: the newest lines, and nothing older.
MAX_NOTE_LINES = 15
MAX_NOTE_AGE = timedelta(days=365)
#: Length of the parts (characters; the reason: ``MAX_REASON_CHARS``); a cut ends with `` …``.
_TITLE_CHARS = 100
_HYPOTHESIS_CHARS = 120
_WORK_CHARS = 120
#: Ideas named in one line, and the length of their titles there.
_GROUP_TITLES = 5
_GROUP_TITLE_CHARS = 60
#: An opening angle bracket that could start a tag (``</x``, ``<!--``, ``<name``, ``< name a="b">``, ``<|name|>``), also
#: with the slash of another alphabet. Formulas stay as they are: ``< 5 %``, ``<= 3``, ``α < β``, ``a<b``, ``当T<Tc时``.
_TAG_START_RE = re.compile(
    r"[<＜﹤](?=\s*(?:[/!?／∕⁄！？]|\\\s*[/／∕⁄]|[|｜]\s*[A-Za-z_]+\s*[|｜]\s*[>＞])|[A-Za-z_][A-Za-z0-9_-]{2}|\s*[A-Za-z_][\w-]*\s+[\w-]+\s*=)"
)
_ANSWERS = {
    RatingAnswer.WORTH: "worth a week of work",
    RatingAnswer.NOT_WORTH: "not worth a week of work",
    RatingAnswer.UNSURE: "cannot tell",
}
#: Most research points of one exploration that are offered for blind rating.
RATING_SET = 5


class NoteLine(BaseModel):
    """One line of the text and the research points it speaks of (several with the same reason share one)."""

    text: str
    ids: list[str]
    source: Literal["rating", "archive"]
    """Where the sentence was typed: a correction goes there (several points: of the newest)."""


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

    ratings: int
    """Research points with such a rating."""
    reasons: int
    """Archived research points with such a reason."""
    mine: bool | None = None
    """The user's answer (``None``: not answered)."""


class MyRating(BaseModel):
    """The user's present rating of one research point."""

    id: str
    title: str
    """The point's present title."""
    changed: bool
    """The card's text was changed after the rating."""
    rating: PointRating


class TableRow(BaseModel):
    """How the user answered where Orange came to this conclusion."""

    checked: bool
    """A verification had a result; ``false``: early screening only."""
    conclusion: Conclusion
    worth: int = 0
    not_worth: int = 0
    unsure: int = 0


class NotCounted(BaseModel):
    """Rated research points that are not in the table, by the first reason that applies."""

    not_blind: int = 0
    older_rubric: int = 0
    other_target: int = 0


class JudgementTable(BaseModel):
    """Blind answers next to Orange's conclusions. Counts only: no measure of agreement."""

    target: str | None
    """The project's present primary target; an answer about another one is not counted."""
    n: int = 0
    rows: list[TableRow] = Field(default_factory=list)
    """Checked points first, then early screening only; each from recommended to not recommended."""
    excluded: NotCounted = Field(default_factory=NotCounted)


class JudgementView(BaseModel):
    """``GET …/judgement``: what the explorers of the next exploration are told and what is held back, the
    user's ratings (newest first) and how they compare with Orange's conclusions."""

    enabled: bool
    """``[explore] use_my_reasons``. Off: ``passed_on`` is what would be passed on."""
    passed_on: Notes
    withheld: list[NoteLine]
    """Lines the user does not want passed on ("do not pass on"); the sentences stay in the project."""
    imported: ImportedOpinions | None = None
    ratings: list[MyRating]
    table: JudgementTable


@dataclass(frozen=True)
class _Note:
    id: str
    idea: ResearchPoint | RatedIdea
    """Whose title and hypothesis are named: a rating is about the text that was rated."""
    label: str
    reason: str
    work: str
    source: Literal["rating", "archive"]
    seq: int
    ts: datetime


def plain_line(text: str) -> str:
    """``text`` as a single line of visible text that can neither open nor close a prompt block."""
    return _TAG_START_RE.sub("‹", fence(" ".join(sanitize_text(text).split()), empty=""))


def _part(text: str, limit: int) -> str:
    """One part of a line: a :func:`plain_line` that cannot close the quotes around it, cut at ``limit``."""
    clean = plain_line(text.replace('"', "'"))
    return clean if len(clean) <= limit else clean[:limit].rstrip() + " …"


def _notes(state: StateContainer, *, withheld: bool) -> list[_Note]:
    """What the user said about each point, newest first: the newer one of the reason of their present rating
    and their reason for archiving, and the work they named. An answer without either says nothing."""
    out = []
    for point in list(state["points"].values()):
        source = note_source(state, point)
        if source is None or held_back(state, point) != withheld:
            continue
        rating, archiving = my_rating(state, point), my_archive_reason(state, point)
        sentence = my_sentence(state, point)
        reason = _part(sentence.reason or "", MAX_REASON_CHARS) if sentence else ""
        work = _part(rating.known_work or "", _WORK_CHARS) if rating else ""
        if not (reason or work):
            continue
        labels = [_ANSWERS[rating.answer]] if rating else []
        last = last_archiving(point)
        if archiving or (last and is_mine(state, last.actor, last.seq or 0)):
            labels.append("archived by the researcher")
        newest = max((e for e in (sentence, rating if work else None) if e), key=lambda e: e.seq or 0)
        idea = rating.idea if rating and source == "rating" else point
        out.append(_Note(point.id, idea, " and ".join(labels), reason, work, source, newest.seq or 0, newest.ts))
    return sorted(out, key=lambda n: n.seq, reverse=True)


def _line(notes: list[_Note]) -> NoteLine:
    first = notes[0]
    if len(notes) == 1:
        parts = (_part(first.idea.title, _TITLE_CHARS), _part(first.idea.hypothesis, _HYPOTHESIS_CHARS))
        head = f'{first.id} "{" — ".join(p for p in parts if p)}"'
    else:
        named = [f'{n.id} "{_part(n.idea.title, _GROUP_TITLE_CHARS)}"' for n in notes[:_GROUP_TITLES]]
        more = [f"and {len(notes) - _GROUP_TITLES} more"] if len(notes) > _GROUP_TITLES else []
        head = f"{len(notes)} ideas: {'; '.join([*named, *more])}"
    text = f"- {head} | {first.label}"
    if first.reason:
        text += f' | why: "{first.reason}"'
    if first.work:
        text += f' | named by the researcher as existing work, not checked: "{first.work}"'
    return NoteLine(text=text, ids=[n.id for n in notes], source=first.source)


def _lines(notes: Iterable[_Note]) -> list[NoteLine]:
    """Points with the same label and the same reason share a line, at the place of their newest; one with a
    named work has its own."""
    groups: dict[tuple[str, ...], list[_Note]] = {}
    for note in notes:
        key = (note.label, note.reason.casefold(), note.id if note.work else "")
        groups.setdefault(key, []).append(note)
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
    points = list(state["points"].values())

    def old(entries: Iterable[Any]) -> int:
        return sum(
            e is not None and typed_by_a_user(e.actor) and (e.seq or 0) <= authorship.imported_seq for e in entries
        )

    reasons = old(archive_reason_entry(point) for point in points)
    ratings = old(point.ratings[-1] for point in points if point.ratings)
    if not (ratings or reasons):
        return None
    return ImportedOpinions(ratings=ratings, reasons=reasons, mine=authorship.claimed)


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


def _my_ratings(state: StateContainer) -> list[MyRating]:
    out = []
    for point in list(state["points"].values()):
        if rating := my_rating(state, point):
            changed = rating.idea.digest != card_digest(point)
            out.append(MyRating(id=point.id, title=point.title, changed=changed, rating=rating))
    return sorted(out, key=lambda r: r.rating.seq, reverse=True)


_ROWS = (Conclusion.RECOMMEND, Conclusion.DOABLE_WITH_GAPS, Conclusion.NOT_RECOMMENDED)


def judgement_table(state: StateContainer, target: str | None) -> JudgementTable:
    """The user's first blind answer about each point against what Orange concluded then, for ``target`` and
    under the present rubric. (A point without a conclusion is never on a blind card.)"""
    rows = {(checked, c): TableRow(checked=checked, conclusion=c) for checked in (True, False) for c in _ROWS}
    excluded = NotCounted()
    for point in list(state["points"].values()):
        mine = my_ratings(state, point)
        blind = next((r for r in mine if r.not_blind is None), None)
        if blind is None:
            excluded.not_blind += bool(mine)
        elif blind.orange.rubric_version != RUBRIC_VERSION:
            excluded.older_rubric += 1
        elif blind.orange.target != target:
            excluded.other_target += 1
        elif row := rows.get((blind.orange.checked, blind.orange.conclusion)):
            setattr(row, blind.answer.value, getattr(row, blind.answer.value) + 1)
    filled = [row for row in rows.values() if row.worth or row.not_worth or row.unsure]
    n = sum(row.worth + row.not_worth + row.unsure for row in filled)
    return JudgementTable(target=target, n=n, rows=filled, excluded=excluded)


def judgement_view(ws: Workspace, now: datetime | None = None) -> JudgementView:
    return JudgementView(
        enabled=ws.config.explore.use_my_reasons,
        passed_on=researcher_notes(ws.state, now or utcnow()),
        withheld=_lines(_notes(ws.state, withheld=True)),
        imported=imported_opinions(ws.state),
        ratings=_my_ratings(ws.state),
        table=judgement_table(ws.state, project_target(ws.config)),
    )


# --- blind rating ----------------------------------------------------------------------------------


class BlindWork(BaseModel):
    """An existing work as the blind card names it, without what the novelty critic wrote about it."""

    model_config = ConfigDict(extra="forbid")

    key: str
    title: str
    year: int | None
    venue: str | None
    url: str | None


class BlindCard(BaseModel):
    """What a colleague would see of a research point. Filled field by field, so that a new field of
    :class:`~orange_core.points.model.ResearchPoint` stays out until somebody decides about it."""

    model_config = ConfigDict(extra="forbid")

    title: str
    problem: str
    hypothesis: str
    motivation: str
    claimed_delta: str
    method: str
    mve_plan: str
    datasets: list[str]
    compute: str
    closest_work: list[BlindWork]


class NextToRate(BaseModel):
    """``GET …/ratings/next``. ``job_id``: the exploration the set belongs to (``None``: none that brought
    new research points has finished yet); ``done`` of ``size`` research points are rated or skipped. ``pid`` … ``card``
    are ``None`` when nothing waits. ``score_seen``: whether the web interface on this computer has shown the point
    with Orange's view (``seen_on``: when first); ``unknown``: the point is older than that record."""

    job_id: str | None = None
    done: int = 0
    size: int = 0
    pid: str | None = None
    digest: str | None = None
    ticket: str | None = None
    card: BlindCard | None = None
    score_seen: ScoreSeen | None = None
    seen_on: datetime | None = None


class OpenDefect(BaseModel):
    """A finding of the reasoning check that is still open."""

    state: Literal["fatal", "undecided", "todo"]
    statement: str


class OrangeView(RatedView):
    """Orange's view at the time of a rating, with the worst present finding of its check."""

    defect: OpenDefect | None = None
    closest_work: BlindWork | None = None
    """Only when novelty is the reason."""


@dataclass(frozen=True)
class _RatingSet:
    job_id: str | None = None
    points: frozenset[str] = frozenset()
    """Every point of the exploration."""
    touched: frozenset[str] = frozenset()
    waiting: tuple[str, ...] = ()
    """What can be offered, in the order of the set."""
    done: int = 0
    size: int = 0

    @property
    def rest(self) -> tuple[str, ...]:
        return self.waiting[: self.size - self.done]


#: A card that is a draft or about to change is not offered.
_NOT_OFFERED = (PointStatus.ARCHIVED, PointStatus.DRAFT, PointStatus.QUEUED, PointStatus.VERIFYING)


def _rating_order(workspace_id: str, pids: Iterable[str]) -> tuple[str, ...]:
    """The order of a hash: the same after a reload, and a place says nothing about a score."""
    return tuple(sorted(pids, key=lambda pid: hashlib.sha256(f"{workspace_id}:{pid}".encode()).hexdigest()))


def _new_points(ws: Workspace, job_id: str, since: int) -> frozenset[str]:
    """Every point the exploration created; none when it archived all of them itself: its report says "no new
    research points" then, so it takes no earlier set away either. What becomes of a point after the run
    changes nothing here, or an older set would come back."""
    created = frozenset(collect_job_points(ws, job_id))
    archived = {
        e.subject
        for e in ws.events.effective_events(since)
        if e.type == ARCHIVED and e.subject in created and (e.idem or "").startswith(f"{job_id}:")
    }
    return created if created - archived else frozenset()


def _rating_set(ws: Workspace) -> _RatingSet:
    """The set of the latest finished exploration that brought new research points: those scored under the present
    rubric that the user has not done anything with."""
    state = ws.state
    jobs = sorted(state.jobs.jobs.values(), key=lambda j: j.created_seq, reverse=True)
    finished = (j for j in jobs if j.kind == JobKind.EXPLORE and j.state in TERMINAL_STATES)
    created = ((j, _new_points(ws, j.id, j.created_seq)) for j in finished)
    job, pids = next(((j, pids) for j, pids in created if pids), (None, frozenset()))
    if job is None:
        return _RatingSet()
    touched = frozenset(touched_by_me(ws))
    waiting = []
    for pid in pids - touched:
        point = state.points.get(pid)
        if point is None or point.origin is not Origin.AGENT or point.status in _NOT_OFFERED:
            continue
        if point.scores and point.rubric_version == RUBRIC_VERSION:
            waiting.append(pid)
    answered = {
        e.subject
        for e in ws.events.effective_events(job.created_seq)
        if e.type in (RATED, RATING_SKIPPED) and e.subject in pids and is_mine(state, e.actor, e.seq)
    }
    size = min(RATING_SET, len(answered) + len(waiting))
    return _RatingSet(job.id, pids, touched, _rating_order(ws.id, waiting), min(len(answered), size), size)


def _work(ref: WorkRef) -> BlindWork:
    return BlindWork(key=ref.key, title=ref.title, year=ref.year, venue=ref.venue, url=ref.url)


def _blind_card(point: ResearchPoint) -> BlindCard:
    return BlindCard(
        title=point.title,
        problem=point.problem,
        hypothesis=point.hypothesis,
        motivation=point.motivation,
        claimed_delta=point.claimed_delta,
        method=point.method,
        mve_plan=point.validation.mve_plan,
        datasets=point.resources.datasets,
        compute=point.resources.compute,
        closest_work=[_work(ref) for ref in point.closest_work],
    )


def next_to_rate(ws: Workspace) -> NextToRate:
    """The research point to rate next, and how far the set is."""
    todo = _rating_set(ws)
    out = NextToRate(job_id=todo.job_id, done=todo.done, size=todo.size)
    point = ws.state.points.get(todo.rest[0]) if todo.rest else None
    if point is None:
        return out
    digest = card_digest(point)
    card = {"pid": point.id, "digest": digest, "ticket": blind_ticket(ws.id, point.id, digest)}
    seen, seen_on = score_seen(ws.id, point)
    return out.model_copy(update={**card, "card": _blind_card(point), "score_seen": seen, "seen_on": seen_on})


def skip_rating(
    points: PointService,
    pid: str | None = None,
    *,
    job_id: str | None = None,
    actor: Actor | None = None,
) -> None:
    """Do not offer ``pid`` again; without it, do not offer what is left of the set (``job_id``: of the set the
    user was shown, nothing when a newer exploration has replaced it). Nothing is written about a point the
    user has done something with."""
    with points.ws.transaction():
        todo = _rating_set(points.ws)
        pids = todo.rest if job_id in (None, todo.job_id) else ()
        if pid is not None:
            if not points.exists(pid):
                raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
            pids = (pid,) if pid in todo.points - todo.touched else ()
        points.skip_ratings(pids, actor=actor)


def _worst_defect(check: ReasoningCheck | None) -> OpenDefect | None:
    order = ("fatal", "undecided", "todo")
    found = sorted((d for d in check.defects if not d.done), key=lambda d: order.index(d.state)) if check else []
    return OpenDefect(state=found[0].state, statement=found[0].statement) if found else None


def orange_view(point: ResearchPoint, rating: PointRating) -> OrangeView:
    """What is shown next to the user's answer once it is given."""
    closest = point.refuted_by or next(iter(point.closest_work), None)
    novelty = rating.orange.reason_key.startswith("points.reason.novelty")
    return OrangeView(
        **rating.orange.model_dump(),
        defect=_worst_defect(point.reasoning_check),
        closest_work=_work(closest) if novelty and closest else None,
    )
