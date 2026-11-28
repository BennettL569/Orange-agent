"""Research direction: ``direction/direction.md`` + the ``direction`` slice (plan §5.5, EXPLORE-PIPELINE §1).

File authority (plan §5.1): ``direction/direction.md`` is written by the user (directly or through
:meth:`DirectionService.set_text`) and is the authoritative text. The event log records its sha256
(``direction.set``), the clarifier's checklist (``direction.analyzed``), the domain scan
(``direction.scanned``), the user's sub-direction choice (``direction.subdirections_selected``),
answered clarification questions and scope notes (``direction.clarified``) and scope / clarification
questions asked again after they were cancelled or answered without a usable choice
(``direction.question_reasked``). Orange writes two derived files: ``direction/clarifications.md``
(answers and sourced assumptions) and ``direction/scan.md``.

Revision: ``direction.set`` and ``direction.subdirections_selected`` count as edits; a hand edit of
``direction.md`` that was not recorded yet counts as one more, so a client that read the old text gets
``409 conflict`` instead of silently overwriting the hand edit. :meth:`DirectionService.set_text`
records such a hand edit (``direction.set`` with ``source: hand_edit``) before the new text, so the
revision after the edit is above the one every client saw.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor, NewEvent
from orange_core.explore import events as xev
from orange_core.i18n import t
from orange_core.runtime_api import QuestionCategory

if TYPE_CHECKING:
    from orange_core.questions.model import Question
    from orange_core.workspace import Workspace

__all__ = [
    "CHECKLIST_ITEMS",
    "COARSE_MIN_MISSING",
    "ITEM_CATEGORY",
    "SCOPE_STAGE",
    "ChecklistEntry",
    "DirectionEmpty",
    "DirectionService",
    "DirectionView",
    "NoScan",
    "SubDirection",
    "UnknownSubdirection",
    "atomic_write_text",
    "means_all",
    "parse_scope_answer",
    "scope_options",
    "sha256_text",
]

CHECKLIST_ITEMS: tuple[str, ...] = ("domain", "problem", "method", "data", "metric", "compute")
#: ``missing >= 3`` ⇒ coarse direction (plan §5.5).
COARSE_MIN_MISSING = 3
#: Checklist item → question category of its clarification question (EXPLORE-PIPELINE §1).
ITEM_CATEGORY: dict[str, QuestionCategory] = {
    "domain": QuestionCategory.SCOPE,
    "problem": QuestionCategory.HYPOTHESIS,
    "method": QuestionCategory.OTHER,
    "data": QuestionCategory.DATASET,
    "metric": QuestionCategory.METRIC,
    "compute": QuestionCategory.BUDGET,
}
CLARIFY_STAGE_PREFIX = "direction.clarify."
SCOPE_STAGE = "direction.scope"
ASKER = "direction_clarifier"

Level = Literal["low", "medium", "high"]


class NoScan(ConflictError):
    """Sub-directions can only be selected after a domain scan proposed them."""

    code = "direction.no_scan"


class UnknownSubdirection(ValidationFailed):
    code = "direction.unknown_subdirection"


class EmptySelection(ValidationFailed):
    code = "direction.empty_selection"


class DirectionEmpty(ValidationFailed):
    """An exploration / domain scan was asked for while there is no research direction text."""

    code = "direction.empty"


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + rename, parents created)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _normalize_text(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    body = "\n".join(lines).strip("\n")
    return body + "\n" if body else ""


_LEADING_NUMBERS = re.compile(r"^\s*(\d+(?:\s*(?:[,，、;；/]|\band\b|和|\s)\s*\d+)*)")


_ALL_ANSWERS = frozenset(
    {
        "all",
        "all of them",
        "all of these",
        "all of the above",
        "all sub-directions",
        "all subdirections",
        "every one",
        "everything",
        "全部",
        "全部都要",
        "全都要",
        "所有",
        "所有方向",
        "全选",
        "都要",
        "都选",
        "以上全部",
        "以上都要",
        "以上所有",
    }
)


def means_all(answer: str) -> bool:
    """Whether a scope answer explicitly asks for every proposed sub-direction ("all", "全部", ...)."""
    text = re.sub(r"[\s.!。！,，;；:：\"'“”]+", " ", (answer or "").casefold()).strip()
    return text in _ALL_ANSWERS


def scope_options(subdirections: list[dict[str, Any]]) -> list[str]:
    """Options of the scope question: the sub-direction titles, without numbering (clients number
    options themselves; answers may still name them by their 1-based number)."""
    return [str(s.get("title") or s.get("id") or "").strip() for s in subdirections]


def _title_key(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(".。!！")


def parse_scope_answer(
    answer: str,
    option_index: int | None,
    subdirection_ids: list[str],
    *,
    titles: list[str] | None = None,
) -> list[str]:
    """Sub-direction ids named by a scope answer: the chosen option (an answer that is - or starts
    with - the title of option ``option_index``, e.g. ``"Title — note"``), an exact title, leading
    1-based numbers (``"1,3"``, ``"2 — note"``, ``"1. Title"``), ids, or the chosen option alone.
    Returns ``[]`` when the answer names none of them.

    Titles are checked before numbers: a title may itself start with a number ("3D shape priors")."""
    n = len(subdirection_ids)
    text = (answer or "").strip()
    found: list[str] = []
    names = [_title_key(x) for x in (titles or [])][:n]
    key = _title_key(text)
    if names and key:
        if option_index is not None and 0 <= option_index < len(names) and names[option_index]:
            if key == names[option_index] or key.startswith(names[option_index]):
                return [subdirection_ids[option_index]]
        exact = [subdirection_ids[i] for i, name in enumerate(names) if name and name == key]
        if exact:
            return exact[:1]
    m = _LEADING_NUMBERS.match(text)
    if m:
        for raw in re.findall(r"\d+", m.group(1)):
            idx = int(raw) - 1
            if 0 <= idx < n:
                found.append(subdirection_ids[idx])
    if not found:
        lowered = text.casefold()
        for sid in subdirection_ids:
            if re.search(rf"(?<![\w-]){re.escape(sid.casefold())}(?![\w-])", lowered):
                found.append(sid)
    if not found and option_index is not None and 0 <= option_index < n:
        found.append(subdirection_ids[option_index])
    return list(dict.fromkeys(found))


# --------------------------------------------------------------------------------------------
# views
# --------------------------------------------------------------------------------------------


class ChecklistEntry(BaseModel):
    item: str
    present: bool
    value: str | None = None
    evidence: str | None = None
    source: Literal["analysis", "answer"] = "analysis"
    question_id: str | None = None


class SubDirection(BaseModel):
    id: str
    title: str
    summary: str = ""
    heat: Level | None = None
    competition: Level | None = None
    compute_need: Level | None = None
    venue_match: Level | None = None
    key_works: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    open_problems: list[str] = Field(default_factory=list)
    selected: bool = False


class DirectionView(BaseModel):
    """What ``GET /direction`` shows (``kind``: ``coarse`` / ``detailed`` / ``None`` = not analysed)."""

    text: str = ""
    revision: int = 0
    text_sha256: str | None = None
    kind: Literal["coarse", "detailed"] | None = None
    analyzed: bool = False
    """The analysis is for the current text."""
    checklist: list[ChecklistEntry] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    summary: str | None = None
    clarification_questions: dict[str, str] = Field(default_factory=dict)
    subdirections: list[SubDirection] = Field(default_factory=list)
    selected: list[str] = Field(default_factory=list)
    scanned: bool = False
    """The latest scan is for the current text."""
    scope_question_id: str | None = None
    last_scan_job_id: str | None = None
    analysis_job_id: str | None = None
    updated_at: datetime | None = None

    def api_dict(self) -> dict[str, Any]:
        """JSON shape of the web API (``Direction`` in web/sdk/src/types.ts: ``kind`` is ``rough`` /
        ``detailed``, sub-directions carry ``compute``)."""
        data = self.model_dump(mode="json")
        data["kind"] = {"coarse": "rough", "detailed": "detailed"}.get(self.kind or "", None)
        data["checklist"] = [{"item": c.item, "present": c.present, "value": c.value} for c in self.checklist]
        data["subdirections"] = [
            {
                "id": s.id,
                "title": s.title,
                "summary": s.summary or None,
                "heat": s.heat,
                "competition": s.competition,
                "compute": s.compute_need,
                "venue_match": s.venue_match,
                "selected": s.selected,
            }
            for s in self.subdirections
        ]
        return data


# --------------------------------------------------------------------------------------------
# service
# --------------------------------------------------------------------------------------------


class DirectionService:
    """Direction text, checklist, scan and sub-direction selection of one workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self.ws = workspace

    # --- reading ------------------------------------------------------------------------------
    @property
    def _state(self) -> xev.DirectionState:
        return self.ws.state.direction

    @property
    def path(self) -> Path:
        return self.ws.paths.direction_md

    @property
    def clarifications_path(self) -> Path:
        return self.ws.paths.direction / "clarifications.md"

    @property
    def scan_path(self) -> Path:
        return self.ws.paths.direction / "scan.md"

    def read_text(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def get(self) -> DirectionView:
        state = self._state
        text = self.read_text()
        sha = sha256_text(text) if text.strip() else None
        revision = state.revision
        if sha != state.text_sha256 and (sha is not None or state.text_sha256 is not None):
            revision += 1  # hand edit of direction.md not recorded yet
        analysis = state.analysis or {}
        analyzed = bool(analysis) and analysis.get("text_sha256") == sha and sha is not None
        clarified = state.clarifications
        checklist: list[ChecklistEntry] = []
        raw = {c.get("item"): c for c in analysis.get("checklist", []) if isinstance(c, dict)}
        if analysis:
            for item in CHECKLIST_ITEMS:
                entry = raw.get(item) or {}
                answer = clarified.get(item)
                if answer is not None and answer.get("answer"):
                    checklist.append(
                        ChecklistEntry(
                            item=item,
                            present=True,
                            value=answer["answer"],
                            evidence=None,
                            source="answer",
                            question_id=answer.get("question_id"),
                        )
                    )
                    continue
                checklist.append(
                    ChecklistEntry(
                        item=item,
                        present=bool(entry.get("present")),
                        value=entry.get("value"),
                        evidence=entry.get("evidence"),
                    )
                )
        scan = state.scan or {}
        selected = set(state.selected)
        subs = []
        for s in scan.get("subdirections", []):
            try:
                subs.append(SubDirection.model_validate({**s, "selected": s.get("id") in selected}))
            except ValueError:
                continue
        return DirectionView(
            text=text,
            revision=revision,
            text_sha256=sha,
            kind=analysis.get("kind") if analysis else None,
            analyzed=analyzed,
            checklist=checklist,
            missing=[c.item for c in checklist if not c.present],
            summary=analysis.get("summary"),
            clarification_questions=dict(analysis.get("questions") or {}),
            subdirections=subs,
            selected=[s.id for s in subs if s.selected],
            scanned=bool(scan) and scan.get("text_sha256") == sha and sha is not None,
            scope_question_id=scan.get("question_id"),
            last_scan_job_id=scan.get("job_id"),
            analysis_job_id=analysis.get("job_id"),
            updated_at=state.updated_at,
        )

    # --- user commands ------------------------------------------------------------------------
    def set_text(self, text: str, *, expected_revision: int, actor: Actor) -> DirectionView:
        """Write ``direction.md`` and record ``direction.set``. ``expected_revision`` must be the
        revision the edit was based on (stale → :class:`~orange_core.errors.ConflictError`). Points are
        flagged ``stale`` (``direction_changed``) when an earlier, different direction existed."""
        body = _normalize_text(text)
        with self.ws.transaction():
            current = self.get()
            if expected_revision != current.revision:
                raise ConflictError(
                    f"the direction changed (revision {current.revision}, expected {expected_revision})",
                    details={"revision": current.revision, "expected_revision": expected_revision},
                )
            recorded = self._state.text_sha256
            previous = recorded or current.text_sha256
            new_sha = sha256_text(body) if body.strip() else None
            earlier = {recorded, current.text_sha256} - {None}
            events = []
            if current.revision != self._state.revision:
                # an unrecorded hand edit of direction.md (counted by get()) is recorded first, so the
                # revision after this edit is strictly above the one every client saw: a second client
                # still holding that revision gets 409 instead of overwriting this edit
                events.append(
                    NewEvent(
                        type=xev.DIRECTION_SET,
                        actor=Actor.system("direction"),
                        subject=xev.DIRECTION_SUBJECT,
                        data={
                            "text_sha256": current.text_sha256,
                            "chars": len(current.text),
                            "previous_sha256": recorded,
                            "source": "hand_edit",
                        },
                    )
                )
                previous = current.text_sha256 or previous
            atomic_write_text(self.path, body)
            events.append(
                NewEvent(
                    type=xev.DIRECTION_SET,
                    actor=actor,
                    subject=xev.DIRECTION_SUBJECT,
                    data={"text_sha256": new_sha, "chars": len(body), "previous_sha256": previous},
                )
            )
            self.ws.commit(events)
            if any(sha != new_sha for sha in earlier):
                from orange_core.points.service import PointService

                PointService(self.ws).mark_stale("direction_changed", actor=Actor.system("direction"))
        return self.get()

    def select_subdirections(self, ids: list[str], *, expected_revision: int, actor: Actor) -> DirectionView:
        """Select the sub-directions exploration should cover (replaces the previous selection). An
        open scope question of the scan is answered with the same choice (so a waiting exploration
        continues)."""
        wanted = [i for i in dict.fromkeys(str(x).strip() for x in ids) if i]
        with self.ws.transaction():
            current = self.get()
            if expected_revision != current.revision:
                raise ConflictError(
                    f"the direction changed (revision {current.revision}, expected {expected_revision})",
                    details={"revision": current.revision, "expected_revision": expected_revision},
                )
            known = [s.id for s in current.subdirections]
            if not known:
                raise NoScan("no domain scan has proposed sub-directions yet", details={})
            unknown = [i for i in wanted if i not in known]
            if unknown:
                raise UnknownSubdirection(
                    f"unknown sub-direction(s): {', '.join(unknown)}",
                    details={"unknown": unknown, "known": known},
                )
            if not wanted:
                raise EmptySelection("select at least one sub-direction", details={"known": known})
            qid = current.scope_question_id
            self.ws.commit(
                NewEvent(
                    type=xev.DIRECTION_SUBDIRECTIONS_SELECTED,
                    actor=actor,
                    subject=xev.DIRECTION_SUBJECT,
                    data={"selected": wanted, "question_id": qid, "source": "user"},
                )
            )
            if qid and actor.kind == "user":
                from orange_core.questions import QuestionService

                qs = QuestionService(self.ws)
                question = qs.get(qid)
                if question.is_open:
                    answer = ", ".join(str(known.index(i) + 1) for i in wanted)
                    qs.answer(qid, answer, actor=actor)
        return self.get()

    # --- pipeline helpers ---------------------------------------------------------------------
    def record_analysis(
        self,
        checklist: list[dict[str, Any]],
        *,
        text_sha256: str,
        summary: str | None,
        job_id: str | None,
        locale: str,
        idem: str,
        ask: bool = True,
        only_current: bool = False,
    ) -> dict[str, Any]:
        """Record ``direction.analyzed`` for the text with ``text_sha256``; for a *detailed* direction
        ask one blocking question per missing item (``ask``). ``kind`` is computed here, never by the
        model: ``coarse`` when at least :data:`COARSE_MIN_MISSING` items are missing (answered
        clarifications count as present). Idempotent per ``idem``. Returns ``{kind, missing,
        questions}``.

        ``only_current`` (the background analysis started by a direction edit): nothing is recorded
        when ``direction.md`` no longer has ``text_sha256`` (returns ``{kind: None, missing: [],
        questions: {}, superseded: True}``), and an analysis already recorded for this text is
        returned instead of a second one (no duplicate clarification questions)."""
        from orange_core.questions import QuestionService

        by_item: dict[str, dict[str, Any]] = {}
        for entry in checklist:
            item = entry.get("item")
            if item in CHECKLIST_ITEMS and item not in by_item:
                by_item[item] = entry
        clean = []
        for item in CHECKLIST_ITEMS:
            entry = by_item.get(item) or {"item": item, "present": False}
            clean.append(
                {
                    "item": item,
                    "present": bool(entry.get("present")),
                    "value": entry.get("value") or None,
                    "evidence": entry.get("evidence") or None,
                }
            )
        with self.ws.transaction():
            prior = self.ws.events.get_by_idem(idem)
            if prior is not None:
                return {
                    "kind": prior.data.get("kind"),
                    "missing": list(prior.data.get("missing") or []),
                    "questions": dict(prior.data.get("questions") or {}),
                }
            if only_current:
                if self.get().text_sha256 != text_sha256:
                    return {"kind": None, "missing": [], "questions": {}, "superseded": True}
                existing = self._state.analysis or {}
                if existing.get("text_sha256") == text_sha256:
                    return {
                        "kind": existing.get("kind"),
                        "missing": list(existing.get("missing") or []),
                        "questions": dict(existing.get("questions") or {}),
                    }
            clarified = self._state.clarifications
            missing = [
                c["item"]
                for c in clean
                if not c["present"] and not (clarified.get(c["item"]) or {}).get("answer")
            ]
            kind = "coarse" if len(missing) >= COARSE_MIN_MISSING else "detailed"
            questions: dict[str, str] = {}
            if kind == "detailed" and ask:
                qs = QuestionService(self.ws)
                for item in missing:
                    entry = by_item.get(item) or {}
                    label = t(f"explore.checklist.{item}", locale)
                    text = (entry.get("question") or "").strip() or t(
                        f"explore.clarify.question.{item}", locale
                    )
                    why = t("explore.clarify.why", locale, item=label)
                    q = qs.ask(
                        text,
                        why,
                        options=[s for s in entry.get("suggestions") or [] if isinstance(s, str)][:4],
                        category=ITEM_CATEGORY[item],
                        job_id=job_id,
                        stage=f"{CLARIFY_STAGE_PREFIX}{item}",
                        asked_by=ASKER,
                        idem=f"{idem}:ask:{item}",
                    )
                    questions[item] = q.id
            self.ws.commit(
                NewEvent(
                    type=xev.DIRECTION_ANALYZED,
                    actor=Actor.agent(ASKER),
                    subject=xev.DIRECTION_SUBJECT,
                    data={
                        "text_sha256": text_sha256,
                        "kind": kind,
                        "missing": missing,
                        "checklist": clean,
                        "summary": summary,
                        "questions": questions,
                        "job_id": job_id,
                    },
                    idem=idem,
                )
            )
        return {"kind": kind, "missing": missing, "questions": questions}

    def ask_note(
        self, question: str, why: str, options: list[str], category: str, *, job_id: str | None, idem: str
    ) -> Question:
        """A direction-level question the clarifier raised itself (``NeedsInput``)."""
        from orange_core.questions import QuestionService

        return QuestionService(self.ws).ask(
            question,
            why,
            options=options,
            category=category,
            job_id=job_id,
            stage=f"{CLARIFY_STAGE_PREFIX}note",
            asked_by=ASKER,
            idem=idem,
        )

    def record_scan(
        self,
        subdirections: list[dict[str, Any]],
        *,
        text_sha256: str,
        job_id: str | None,
        queries: list[str],
        works: list[dict[str, Any]],
        dropped_keys: list[str],
        overview: str,
        locale: str,
        idem: str,
    ) -> dict[str, Any]:
        """Write ``direction/scan.md``, ask the blocking ``scope`` question (options = sub-directions,
        several may be chosen: "1,3") and record ``direction.scanned``. Idempotent per ``idem``.
        Returns ``{subdirections, question_id}``."""
        from orange_core.points.views import slugify
        from orange_core.questions import QuestionService

        with self.ws.transaction():
            prior = self.ws.events.get_by_idem(idem)
            if prior is not None:
                return {
                    "subdirections": list(prior.data.get("subdirections") or []),
                    "question_id": prior.data.get("question_id"),
                }
            subs: list[dict[str, Any]] = []
            used: set[str] = set()
            for index, raw in enumerate(subdirections, start=1):
                slug = slugify(str(raw.get("title") or ""), max_len=24)
                sid = f"sd{index}-{slug}" if slug else f"sd{index}"
                while sid in used:
                    sid += "x"
                used.add(sid)
                subs.append({**raw, "id": sid})
            atomic_write_text(self.scan_path, render_scan_md(subs, works, queries, overview, locale))
            qid: str | None = None
            if subs:
                options = scope_options(subs)
                q = QuestionService(self.ws).ask(
                    t("explore.scope.question", locale, n=len(subs)),
                    t("explore.scope.why", locale),
                    options=options,
                    category=QuestionCategory.SCOPE,
                    job_id=job_id,
                    stage=SCOPE_STAGE,
                    asked_by=ASKER,
                    idem=f"{idem}:scope",
                )
                qid = q.id
            self.ws.commit(
                NewEvent(
                    type=xev.DIRECTION_SCANNED,
                    actor=Actor.agent(ASKER),
                    subject=xev.DIRECTION_SUBJECT,
                    data={
                        "text_sha256": text_sha256,
                        "subdirections": subs,
                        "question_id": qid,
                        "job_id": job_id,
                        "queries": list(queries),
                        "works": len(works),
                        "dropped_keys": list(dropped_keys),
                    },
                    idem=idem,
                )
            )
        return {"subdirections": subs, "question_id": qid}

    def apply_scope_answer(
        self,
        answer: str,
        option_index: int | None,
        *,
        question_id: str | None,
        idem: str,
        locale: str = "en",
    ) -> list[str]:
        """Record the sub-directions chosen by answering the scope question (unless the user already
        selected them for this scan through :meth:`select_subdirections`). Returns the selected ids.

        The scope question is blocking, so it has no default: only an answer that names
        sub-directions (numbers, ids, the chosen option, titles) or explicitly says "all" selects
        anything. Any other answer selects nothing, is kept as a clarification note (it usually says
        what the user wants instead) and ``[]`` is returned; the caller asks again
        (:meth:`reask_question`)."""
        with self.ws.transaction():
            state = self._state
            scan = state.scan or {}
            ids = [s["id"] for s in scan.get("subdirections", [])]
            titles = [str(s.get("title") or "") for s in scan.get("subdirections", [])]
            selection = state.selection or {}
            if selection and selection.get("scan_seq") == scan.get("seq") and state.selected:
                return list(state.selected)
            prior = self.ws.events.get_by_idem(idem)
            if prior is not None:
                return list(prior.data.get("selected") or [])
            chosen = parse_scope_answer(answer, option_index, ids, titles=titles) or (
                list(ids) if means_all(answer) else []
            )
            if not chosen:
                note_key = f"note:{question_id}" if question_id else None
                if note_key and (answer or "").strip() and note_key not in state.clarifications:
                    self.ws.commit(
                        NewEvent(
                            type=xev.DIRECTION_CLARIFIED,
                            actor=Actor.user(),
                            subject=xev.DIRECTION_SUBJECT,
                            data={
                                "item": note_key,
                                "question_id": question_id,
                                "answer": answer.strip(),
                                "category": QuestionCategory.SCOPE.value,
                            },
                            idem=f"{idem}:note",
                        )
                    )
                    self.write_clarifications_md(locale)
                return []
            self.ws.commit(
                NewEvent(
                    type=xev.DIRECTION_SUBDIRECTIONS_SELECTED,
                    actor=Actor.system("direction"),
                    subject=xev.DIRECTION_SUBJECT,
                    data={
                        "selected": chosen,
                        "question_id": question_id,
                        "source": "answer",
                        "answer": answer,
                    },
                    idem=idem,
                )
            )
            return chosen

    def reask_question(
        self,
        item: str,
        *,
        job_id: str | None,
        locale: str,
        idem: str,
        unclear_answer: str | None = None,
    ) -> str | None:
        """Make sure the scope question (``item="scope"``) or the clarification question of a
        checklist item can still be answered and return the id to wait for.

        The recorded question is kept while it is open or answered. When it was cancelled (e.g. the
        job that asked it was cancelled) or is missing, the same question is asked again; with
        ``unclear_answer`` (the scope answer named no sub-direction) the scope question is asked again
        quoting that answer. The new id replaces the old one in the direction state
        (``direction.question_reasked``), so selecting sub-directions in the web UI answers it.
        Idempotent per ``idem``. Returns ``None`` when there is nothing to ask (no scan proposals /
        no question for the item)."""
        from orange_core.errors import OrangeError
        from orange_core.questions import QuestionService, QuestionStatus

        if item != "scope" and item not in CHECKLIST_ITEMS:
            raise ValueError(f"unknown direction question item {item!r}")
        qs = QuestionService(self.ws)
        with self.ws.transaction():
            prior = self.ws.events.get_by_idem(idem)
            if prior is not None:
                return prior.data.get("question_id") or None
            state = self._state
            scan = state.scan or {}
            analysis = state.analysis or {}
            subs = [s for s in scan.get("subdirections", []) if isinstance(s, dict)]
            if item == "scope":
                current = scan.get("question_id") or None
                if not subs:
                    return current
            else:
                current = (analysis.get("questions") or {}).get(item) or None
                if current is None:
                    return None
            old: Question | None = None
            if current:
                try:
                    old = qs.get(current)
                except OrangeError:
                    old = None
            if old is not None and (
                old.status is QuestionStatus.OPEN
                or (old.status is QuestionStatus.ANSWERED and unclear_answer is None)
            ):
                return old.id
            if item == "scope":
                n = len(subs)
                text = (
                    t("explore.scope.reask", locale, n=n, answer=" ".join(unclear_answer.split())[:200])
                    if unclear_answer is not None
                    else t("explore.scope.question", locale, n=n)
                )
                why = t("explore.scope.why", locale)
                options = scope_options(subs)
                category: QuestionCategory | str = QuestionCategory.SCOPE
                stage = SCOPE_STAGE
            elif old is not None:
                text, why, options, category, stage = (
                    old.text,
                    old.why,
                    list(old.options),
                    old.category,
                    old.stage or f"{CLARIFY_STAGE_PREFIX}{item}",
                )
            else:
                label = t(f"explore.checklist.{item}", locale)
                text = t(f"explore.clarify.question.{item}", locale)
                why = t("explore.clarify.why", locale, item=label)
                options, category, stage = [], ITEM_CATEGORY[item], f"{CLARIFY_STAGE_PREFIX}{item}"
            q = qs.ask(
                text,
                why,
                options=options,
                category=category,
                job_id=job_id,
                stage=stage,
                asked_by=ASKER,
                idem=f"{idem}:ask",
            )
            self.ws.commit(
                NewEvent(
                    type=xev.DIRECTION_QUESTION_REASKED,
                    actor=Actor.agent(ASKER),
                    subject=xev.DIRECTION_SUBJECT,
                    data={
                        "item": item,
                        "question_id": q.id,
                        "previous_question_id": current,
                        "job_id": job_id,
                        "reason": "unclear_answer" if unclear_answer is not None else "not_answerable",
                    },
                    idem=idem,
                )
            )
            return q.id

    def apply_answer(self, question: Question, *, locale: str) -> dict[str, Any]:
        """Apply an answered direction-level question right away, so the direction view, the inbox
        and ``direction/clarifications.md`` are current without waiting for an exploration's gate
        (which applies the same answer again idempotently):

        * the scan's **scope** question: record the chosen sub-directions
          (:meth:`apply_scope_answer`); an answer naming none is kept as a note and the scope
          question is asked again at once (:meth:`reask_question`);
        * a **clarification** question (``direction.clarify.*`` stage): record it and rewrite
          ``clarifications.md`` (:meth:`sync_clarifications`).

        Returns ``{"selected": [...]}``, ``{"reasked": qid}``, ``{"clarified": [...]}`` or ``{}`` for
        any other question. Idempotent per question (idempotency keys ``answer:<qid>:…``)."""
        if question.point_id or question.answer is None:
            return {}
        stage = question.stage or ""
        if stage == SCOPE_STAGE:
            scan = self._state.scan or {}
            if not scan.get("subdirections"):
                return {}
            chosen = self.apply_scope_answer(
                question.answer,
                question.option_index,
                question_id=question.id,
                idem=f"answer:{question.id}:scope",
                locale=locale,
            )
            if chosen:
                return {"selected": list(chosen)}
            if scan.get("question_id") not in (None, question.id):
                return {}  # an older scope question: the current one is still open
            qid = self.reask_question(
                "scope",
                job_id=None,
                locale=locale,
                idem=f"answer:{question.id}:reask",
                unclear_answer=question.answer,
            )
            return {"reasked": qid} if qid and qid != question.id else {}
        if stage.startswith(CLARIFY_STAGE_PREFIX):
            return {"clarified": self.sync_clarifications(locale=locale, idem_prefix=f"answer:{question.id}")}
        return {}

    def sync_clarifications(self, *, locale: str, idem_prefix: str) -> list[str]:
        """Record ``direction.clarified`` for every answered clarification question not recorded yet
        and rewrite ``direction/clarifications.md`` (answers + sourced direction-level assumptions).
        Returns the items newly recorded."""
        from orange_core.questions import QuestionService, QuestionStatus

        qs = QuestionService(self.ws)
        new: list[str] = []
        with self.ws.transaction():
            for q in qs.list(QuestionStatus.ANSWERED):
                if not (q.stage or "").startswith(CLARIFY_STAGE_PREFIX) or q.point_id:
                    continue
                item = q.stage[len(CLARIFY_STAGE_PREFIX) :]
                key = item if item in CHECKLIST_ITEMS else f"note:{q.id}"
                if (self._state.clarifications.get(key) or {}).get("question_id") == q.id:
                    continue
                self.ws.commit(
                    NewEvent(
                        type=xev.DIRECTION_CLARIFIED,
                        actor=Actor.user(),
                        subject=xev.DIRECTION_SUBJECT,
                        data={
                            "item": key,
                            "question_id": q.id,
                            "answer": q.answer or "",
                            "category": q.category.value,
                            "question": q.text,
                        },
                        idem=f"{idem_prefix}:clarified:{q.id}",
                    )
                )
                new.append(key)
            self.write_clarifications_md(locale)
        return new

    def write_clarifications_md(self, locale: str) -> None:
        from orange_core.questions import QuestionService

        qs = QuestionService(self.ws)
        lines = [
            f"# {t('explore.clarifications.title', locale)}",
            "",
            t("explore.clarifications.note", locale),
            "",
        ]
        entries = sorted(self._state.clarifications.values(), key=lambda c: c.get("ts") or "")
        if not entries:
            lines += [t("explore.clarifications.none", locale), ""]
        for entry in entries:
            item = entry["item"]
            label = (
                t(f"explore.checklist.{item}", locale)
                if item in CHECKLIST_ITEMS
                else t("explore.checklist.note", locale)
            )
            question_text = ""
            if entry.get("question_id"):
                try:
                    question_text = qs.get(entry["question_id"]).text
                except Exception:  # pragma: no cover - question purged / unknown
                    question_text = ""
            lines.append(f"## {label}")
            lines.append("")
            if question_text:
                lines.append(f"**{entry.get('question_id')}** {question_text}")
                lines.append("")
            lines.append(f"{t('explore.clarifications.answer', locale)}: {entry.get('answer', '')}")
            lines.append("")
        assumptions = [a for a in qs.list_assumptions() if a.point_id is None]
        if assumptions:
            lines += [f"## {t('explore.clarifications.assumptions', locale)}", ""]
            for a in assumptions:
                basis = f"{a.basis.kind.value}: {a.basis.ref}"
                lines.append(f"- **{a.id}** {a.text} ({t('explore.clarifications.basis', locale)}: {basis})")
            lines.append("")
        atomic_write_text(self.clarifications_path, "\n".join(lines).rstrip() + "\n")

    def clarifications_text(self) -> str:
        """Answered clarifications as compact text for prompts (``none`` when there are none)."""
        entries = sorted(self._state.clarifications.values(), key=lambda c: c.get("ts") or "")
        if not entries:
            return "none"
        return "\n".join(f"- {e['item']}: {e.get('answer', '')}" for e in entries)


def render_scan_md(
    subs: list[dict[str, Any]], works: list[dict[str, Any]], queries: list[str], overview: str, locale: str
) -> str:
    """``direction/scan.md``: overview, proposed sub-directions, retrieved works, queries."""
    titles = {w.get("key"): w.get("title") for w in works}
    lines = [f"# {t('explore.scan.title', locale)}", ""]
    if overview:
        lines += [overview.strip(), ""]
    lines += [f"## {t('explore.scan.subdirections', locale)}", ""]
    for i, s in enumerate(subs, start=1):
        lines.append(f"### {i}. {s.get('title', '')} (`{s.get('id')}`)")
        lines.append("")
        if s.get("summary"):
            lines += [str(s["summary"]).strip(), ""]
        facts = []
        for key in ("heat", "competition", "compute_need", "venue_match"):
            if s.get(key):
                facts.append(f"{t(f'explore.scan.{key}', locale)}: {t(f'explore.level.{s[key]}', locale)}")
        if facts:
            lines += ["- " + "\n- ".join(facts), ""]
        if s.get("datasets"):
            lines += [f"{t('explore.scan.datasets', locale)}: {', '.join(s['datasets'])}", ""]
        if s.get("open_problems"):
            lines.append(f"{t('explore.scan.open_problems', locale)}:")
            lines += [f"- {p}" for p in s["open_problems"]]
            lines.append("")
        if s.get("key_works"):
            lines.append(f"{t('explore.scan.key_works', locale)}:")
            lines += [f"- `{k}` {titles.get(k) or ''}".rstrip() for k in s["key_works"]]
            lines.append("")
    lines += [f"## {t('explore.scan.works', locale, n=len(works))}", ""]
    for w in works:
        meta = ", ".join(str(x) for x in (w.get("year"), w.get("venue")) if x)
        cited = w.get("cited_by")
        extra = f"; {t('explore.scan.cited_by', locale, n=cited)}" if isinstance(cited, int) else ""
        lines.append(
            f"- `{w.get('key')}` {w.get('title', '')}" + (f" ({meta}{extra})" if meta or extra else "")
        )
    lines.append("")
    if queries:
        lines += [f"## {t('explore.scan.queries', locale)}", ""]
        lines += [f"- {q}" for q in queries]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
