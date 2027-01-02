"""Projection slice ``papers`` (ARCHITECTURE.md §4; ``docs/dev/WRITING.md`` §2).

Event types owned here (``subject`` is the paper id)::

    paper.created          {display_id, dir, title, type, paper_language, venue, template, points,
                            experiments, runs, authors, format?, toml_sha256}   format: the keys set in [format]
    paper.updated          {changed: [keys], toml_sha256, + the same metadata}   paper.toml was edited
    paper.outline_proposed {sha256}
    paper.outline_confirmed {sha256}
    paper.section_written  {section, sha256}
    paper.built            {ok, stage, engine, program, template, bibliography, errors, warnings, pages,
                            pdf, pdf_sha256, sources_sha256, template_sha256?, duration_ms, undefined_citations?,
                            undefined_references?, issues?: [{severity, stage, code, file?, line?,
                            column?, key?, token?, detail?, message?}], format?: {v, pages, issues, more,
                            unchecked, names, names_in_pdf?, places, more_places}}   format: facts about
                            the PDF, without a word of the paper and without a name
    paper.word_exported    {ok, stage, file, sha256, bytes, pandoc_version, csl, reference_doc,
                            figure_converter, sources_sha256, equations, figures, tables, cited,
                            layout_ignored, timed_out, duration_ms, errors, warnings, issues}
    paper.linted           {ok, findings, raw_numbers, files}
    paper.cite_checked     {ok, errors, warnings, todos, cited}
    paper.cite_support_checked {job_id, path, sha256, pairs, supported, partly_supported, contradicted,
                            not_found, cannot_check, weak, lowered, calls, cached, skipped}
    paper.review_started   {round, job_id?}
    paper.reviewed         {round, job_id?, aborted?, blockers, majors, minors, open_blockers, dropped,
                            downgraded, hidden_pieces, failed_reviewers, sources_sha256, pdf_sha256, path}
                           (hidden_pieces: pieces of the hidden_text blocker, clipped_figure not counted)
    paper.review_accepted  {round, items, reason, cause?, sources_sha256?}   round 0: no self-check at all (a waiver)
                           (cause format_changed: only the format was changed, the round stands for the new paper.toml)
    paper.format_accepted  {gate, reason, venue?, names?, places?: [hash], more?}   by the user: names_printed for this
                           venue and setting, not_anonymous for these places (``more``: that were only counted)
    paper.ai_use_recorded  {entry_id, target, ref, action, model}
    paper.status_changed   {from, to, action, status_before?, status_before_cancel?, sources_sha256?,
                            reason?}
    paper.references_proposed {job_id, proposals: [{id, description, reason, section, candidates:
                            [{key, title, year, venue, authors, work, verification}]}]}
    paper.reference_accepted  {proposal_id, candidate, key, citekey}
    paper.reference_dismissed {proposal_id}

``paper.section_written`` carries ``job_id`` when the writing job wrote the section (a resumed job
skips the sections it already wrote and that nobody changed since) and ``needed_references`` (keyword
descriptions of works the section asked for), so that a resumed job still searches them. ``paper.references_proposed``
records works the writing job found and verified for the citations a section asked for; they are
proposals: nothing is cited until the user accepts one into the library
(``paper.reference_accepted``) and a later revision cites it.

A review round (``docs/dev/WRITING.md`` part 3) is a pre-submission self-check: ``paper.reviewed``
records the counts of its items, the ids of its blockers and the reviewers whose call failed;
``paper.review_accepted`` records the user's explicit acceptance of the remaining blockers of that round
(they no longer block the submittable state) and, with ``sources_sha256``, that the round stands for
sources changed since it was reviewed (the ``review_outdated`` gate). An ``aborted`` round (the job stopped while reviewing) leaves ``last_review``
unchanged.

``issues`` of ``paper.built`` and ``paper.word_exported`` are the first errors and first warnings
(at most :data:`~orange_core.papers.model.BUILD_ISSUES_KEPT` of each, with file and line), so clients
show where a build or export failed without running it again; ``errors`` / ``warnings`` stay the full counts. A build
step of a job that runs again (at least once) writes a second ``paper.built`` only when its build
differs from the last recorded one, under ``<key>:rev<revision>`` (``PaperService._record_build``). Every
event but ``paper.ai_use_recorded`` also adds an entry to :attr:`~orange_core.papers.model.Paper.history`
(the paper's timeline, capped at :data:`~orange_core.papers.model.HISTORY_KEPT`).

``status_before_cancel`` (archiving a cancelled paper) keeps the status before the cancellation, so
that ``restore`` → ``cancelled`` → ``resume`` returns to it; ``sources_sha256`` (``mark_submittable``)
is the fingerprint of the sources that passed the gates.

``paper.created`` is a ``*.created`` event with a display id, so the foundation counters allocate
paper ids per prefix. Status changes come only from ``paper.status_changed`` (planned by
:func:`orange_core.papers.states.plan_transition` in the service); the other events record facts.
Reducers are tolerant and replace the frozen :class:`~orange_core.papers.model.Paper` objects.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from orange_core.events import EntityRow, Event, register_slice
from orange_core.papers.model import (
    BUILD_ISSUES_KEPT,
    HISTORY_KEPT,
    BuildRecord,
    LayoutFacts,
    Paper,
    PaperType,
    WordRecord,
)

__all__ = [
    "EVENT_TYPES",
    "PAPER_AI_USE_RECORDED",
    "PAPER_BUILT",
    "PAPER_CITE_CHECKED",
    "PAPER_CITE_SUPPORT_CHECKED",
    "PAPER_CREATED",
    "PAPER_FORMAT_ACCEPTED",
    "PAPER_LINTED",
    "PAPER_OUTLINE_CONFIRMED",
    "PAPER_OUTLINE_PROPOSED",
    "PAPER_REFERENCES_PROPOSED",
    "PAPER_REFERENCE_ACCEPTED",
    "PAPER_REFERENCE_DISMISSED",
    "PAPER_REVIEWED",
    "PAPER_REVIEW_ACCEPTED",
    "PAPER_REVIEW_STARTED",
    "PAPER_SECTION_WRITTEN",
    "PAPER_STATUS_CHANGED",
    "PAPER_UPDATED",
    "PAPER_WORD_EXPORTED",
    "SLICE_NAME",
    "PapersState",
    "build_record",
    "metadata_data",
    "overlay_metadata",
    "word_record",
]

SLICE_NAME = "papers"
PAPER_CREATED = "paper.created"
PAPER_UPDATED = "paper.updated"
PAPER_OUTLINE_PROPOSED = "paper.outline_proposed"
PAPER_OUTLINE_CONFIRMED = "paper.outline_confirmed"
PAPER_SECTION_WRITTEN = "paper.section_written"
PAPER_BUILT = "paper.built"
PAPER_WORD_EXPORTED = "paper.word_exported"
PAPER_LINTED = "paper.linted"
PAPER_CITE_CHECKED = "paper.cite_checked"
PAPER_CITE_SUPPORT_CHECKED = "paper.cite_support_checked"
PAPER_REVIEW_STARTED = "paper.review_started"
PAPER_REVIEWED = "paper.reviewed"
PAPER_REVIEW_ACCEPTED = "paper.review_accepted"
PAPER_FORMAT_ACCEPTED = "paper.format_accepted"
PAPER_AI_USE_RECORDED = "paper.ai_use_recorded"
PAPER_STATUS_CHANGED = "paper.status_changed"
PAPER_REFERENCES_PROPOSED = "paper.references_proposed"
PAPER_REFERENCE_ACCEPTED = "paper.reference_accepted"
PAPER_REFERENCE_DISMISSED = "paper.reference_dismissed"
EVENT_TYPES = (
    PAPER_CREATED,
    PAPER_UPDATED,
    PAPER_OUTLINE_PROPOSED,
    PAPER_OUTLINE_CONFIRMED,
    PAPER_SECTION_WRITTEN,
    PAPER_BUILT,
    PAPER_WORD_EXPORTED,
    PAPER_LINTED,
    PAPER_CITE_CHECKED,
    PAPER_CITE_SUPPORT_CHECKED,
    PAPER_REVIEW_STARTED,
    PAPER_REVIEWED,
    PAPER_AI_USE_RECORDED,
    PAPER_STATUS_CHANGED,
    PAPER_REFERENCES_PROPOSED,
    PAPER_REFERENCE_ACCEPTED,
    PAPER_REFERENCE_DISMISSED,
    PAPER_REVIEW_ACCEPTED,
    PAPER_FORMAT_ACCEPTED,
)
_STATUSES = frozenset(
    {
        "draft",
        "outline_pending",
        "outline_confirmed",
        "drafting",
        "built",
        "reviewing",
        "revising",
        "submittable",
        "cancelled",
        "archived",
    }
)


class PapersState(dict[str, Paper]):
    """Paper id → :class:`Paper` (read it through :class:`~orange_core.papers.service.PaperService`)."""


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _ids(value: Any) -> tuple[str, ...]:
    return tuple(x for x in value if isinstance(x, str)) if isinstance(value, list) else ()


def _authors_sha256(authors: list[Any]) -> str:
    raw = json.dumps([a.model_dump(mode="json") for a in authors], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def metadata_data(toml: Any) -> dict[str, Any]:
    """The metadata part of ``paper.created`` / ``paper.updated`` from a :class:`PaperToml`."""
    rewritten = toml.disclosure.ai_text_rewritten_on
    settings = toml.format.model_dump(mode="json", exclude_none=True)
    return {
        "title": toml.title,
        "type": toml.type.value,
        "paper_language": toml.paper_language,
        "venue": toml.venue,
        "template": toml.template,
        "points": list(toml.points),
        "experiments": list(toml.experiments),
        "runs": list(toml.runs),
        "authors": len(toml.authors),
        "authors_sha256": _authors_sha256(toml.authors),
        "keywords": list(toml.keywords),
        "sections": list(toml.sections),
        "appendix": list(toml.appendix),
        "values": {k: v.model_dump(mode="json", exclude_none=True) for k, v in sorted(toml.values.items())},
        "review": {"max_rounds": toml.review.max_rounds, "panel": toml.review.panel},
        "disclosure": {
            "ai_text_rewritten_on": rewritten.isoformat() if rewritten is not None else None,
            "statement": toml.disclosure.statement,
        },
        **({"format": settings} if settings else {}),
    }


def _metadata(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if _str(data.get("title")):
        out["title"] = data["title"]
    try:
        out["type"] = PaperType(data.get("type"))
    except ValueError:
        pass
    if _str(data.get("paper_language")):
        out["paper_language"] = data["paper_language"]
    if "venue" in data:
        out["venue"] = _str(data.get("venue"))
    if "template" in data:
        out["template"] = _str(data.get("template"))
    for key in ("points", "experiments", "runs"):
        if key in data:
            out[key] = _ids(data.get(key))
    if _int(data.get("authors")) is not None:
        out["authors"] = data["authors"]
    if _str(data.get("authors_sha256")):
        out["authors_sha256"] = data["authors_sha256"]
    for key in ("keywords", "sections", "appendix"):
        if isinstance(data.get(key), list):
            out[key] = _ids(data.get(key))
    if isinstance(data.get("values"), dict):
        out["values"] = {
            str(k): dict(v) for k, v in data["values"].items() if isinstance(k, str) and isinstance(v, dict)
        }
    if isinstance(data.get("review"), dict):
        rev = data["review"]
        out["review"] = {
            "max_rounds": _int(rev.get("max_rounds")),
            "panel": rev.get("panel") if isinstance(rev.get("panel"), bool) else None,
        }
    if isinstance(data.get("disclosure"), dict):
        disc = data["disclosure"]
        out["disclosure"] = {
            "ai_text_rewritten_on": _str(disc.get("ai_text_rewritten_on")),
            "statement": _str(disc.get("statement")),
        }
    out["format"] = dict(data["format"]) if isinstance(data.get("format"), dict) else None
    if _str(data.get("toml_sha256")):
        out["toml_sha256"] = data["toml_sha256"]
    return out


def overlay_metadata(paper: Paper, toml: Any) -> Paper:
    """Copy ``paper`` with the settings that come from ``paper.toml`` replaced by ``toml`` (through
    :func:`metadata_data`, so shapes match ``paper.updated``). Status, history, revision and
    ``toml_sha256`` stay as recorded."""
    return paper.model_copy(update=_metadata(metadata_data(toml)))


#: ``paper.*`` event → the data keys its :attr:`Paper.history` entry keeps (scalars and lists of
#: strings only; ``paper.ai_use_recorded`` is not in the history: the AI-use ledger lists it).
_HISTORY_KEYS: dict[str, tuple[str, ...]] = {
    "paper.created": ("venue", "type", "paper_language"),
    "paper.updated": ("changed",),
    "paper.outline_proposed": (),
    "paper.outline_confirmed": (),
    "paper.section_written": ("section", "job_id"),
    "paper.built": (
        "ok",
        "stage",
        "errors",
        "warnings",
        "pages",
        "undefined_citations",
        "undefined_references",
    ),
    "paper.word_exported": ("ok", "stage", "errors", "warnings", "csl"),
    "paper.linted": ("ok", "findings"),
    "paper.cite_checked": ("ok", "errors", "warnings", "todos"),
    "paper.cite_support_checked": (
        "job_id",
        "pairs",
        "supported",
        "partly_supported",
        "contradicted",
        "not_found",
        "cannot_check",
        "weak",
        "lowered",
    ),
    "paper.review_started": ("round", "job_id"),
    "paper.reviewed": ("round", "job_id", "aborted", "blockers", "majors", "minors"),
    "paper.review_accepted": ("round", "reason", "cause"),
    "paper.format_accepted": ("gate", "reason"),
    "paper.status_changed": ("from", "to", "action", "reason"),
    "paper.references_proposed": ("job_id",),
    "paper.reference_accepted": ("proposal_id", "citekey"),
    "paper.reference_dismissed": ("proposal_id",),
}
_HISTORY_TEXT_MAX = 300


def _history_value(value: Any) -> Any:
    if isinstance(value, str):
        return value[:_HISTORY_TEXT_MAX]
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, list):
        return [x[:80] for x in value if isinstance(x, str)][:20]
    return None


def _history_entry(event: Event) -> dict[str, Any] | None:
    keys = _HISTORY_KEYS.get(event.type)
    if keys is None:
        return None
    data = {k: _history_value(event.data[k]) for k in keys if k in event.data}
    if event.type == "paper.references_proposed" and isinstance(event.data.get("proposals"), list):
        data["count"] = len(event.data["proposals"])
    if event.type == "paper.updated" and isinstance(event.data.get("format"), dict):
        data["page_limit"] = _int(event.data["format"].get("page_limit"))
    for name, key in (("paper.review_accepted", "items"), ("paper.format_accepted", "places")):
        if event.type == name and isinstance(event.data.get(key), list):
            data[key] = len(event.data[key]) + (_int(event.data.get("more")) or 0)
    return {
        "seq": event.seq,
        "ts": event.ts.isoformat(),
        "type": event.type.removeprefix("paper."),
        "actor": {"kind": event.actor.kind, "id": event.actor.id},
        "data": {k: v for k, v in data.items() if v is not None},
    }


def _with_history(paper: Paper, event: Event) -> tuple[dict[str, Any], ...]:
    entry = _history_entry(event)
    if entry is None:
        return paper.history
    return (*paper.history, entry)[-HISTORY_KEPT:]


def _touch(state: PapersState, event: Event, update: dict[str, Any]) -> None:
    paper = state.get(event.subject or "")
    if paper is None:
        return
    state[paper.id] = paper.model_copy(
        update={
            **update,
            "history": _with_history(paper, event),
            "revision": paper.revision + 1,
            "updated_seq": event.seq,
            "updated_at": event.ts,
        }
    )


def _on_created(state: PapersState, event: Event) -> None:
    data = event.data
    pid = _str(data.get("display_id")) or _str(event.subject)
    if not pid or pid in state:
        return
    try:
        paper = Paper(
            id=pid,
            dir=_str(data.get("dir")) or f"papers/{pid}",
            status="draft",
            created_at=event.ts,
            updated_at=event.ts,
            updated_seq=event.seq,
            **_metadata(data),
        )
    except ValueError:
        return
    state[pid] = paper.model_copy(update={"history": _with_history(paper, event)})


def _on_updated(state: PapersState, event: Event) -> None:
    _touch(state, event, _metadata(event.data))


def _on_outline_proposed(state: PapersState, event: Event) -> None:
    _touch(state, event, {"outline_sha256": _str(event.data.get("sha256"))})


def _on_section_written(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    section = _str(event.data.get("section"))
    if paper is None or section is None:
        return
    written = (
        paper.sections_written if section in paper.sections_written else (*paper.sections_written, section)
    )
    _touch(state, event, {"sections_written": written})


def build_record(data: dict[str, Any], at: datetime | None = None) -> BuildRecord | None:
    """The :class:`~orange_core.papers.model.BuildRecord` the data of a ``paper.built`` event projects
    to (``None`` when it is malformed)."""
    try:
        return BuildRecord(
            ok=data.get("ok") is True,
            stage=_str(data.get("stage")) or "compile",
            engine=_str(data.get("engine")),
            engine_version=_str(data.get("engine_version")),
            image_digest=_str(data.get("image_digest")),
            program=_str(data.get("program")),
            template=_str(data.get("template")),
            bibliography=_str(data.get("bibliography")),
            errors=_int(data.get("errors")) or 0,
            warnings=_int(data.get("warnings")) or 0,
            pages=_int(data.get("pages")),
            pdf=_str(data.get("pdf")),
            pdf_sha256=_str(data.get("pdf_sha256")),
            sources_sha256=_str(data.get("sources_sha256")),
            template_sha256=_str(data.get("template_sha256")),
            duration_ms=_int(data.get("duration_ms")),
            undefined_citations=_int(data.get("undefined_citations")) or 0,
            undefined_references=_int(data.get("undefined_references")) or 0,
            issues=_issues(data.get("issues")),
            format=_format(data.get("format")),
            at=at,
        )
    except ValueError:
        return None


def _format(value: Any) -> LayoutFacts | None:
    """The facts about the PDF (tolerant: unreadable ones are as if the build had none)."""
    try:
        return LayoutFacts.model_validate(value) if isinstance(value, dict) else None
    except ValueError:
        return None


def _on_built(state: PapersState, event: Event) -> None:
    record = build_record(event.data, event.ts)
    if record is not None:
        _touch(state, event, {"last_build": record})


_ISSUE_TEXT = {
    "code": 80,
    "stage": 20,
    "severity": 10,
    "file": 300,
    "key": 200,
    "token": 200,
    "detail": 300,
    "message": 500,
}


def _issues(value: Any) -> tuple[dict[str, Any], ...]:
    """The issues of a build or Word event (tolerant: malformed entries are skipped)."""
    if not isinstance(value, list):
        return ()
    out: list[dict[str, Any]] = []
    for item in value[: 2 * BUILD_ISSUES_KEPT]:
        if not isinstance(item, dict) or not _str(item.get("code")):
            continue
        issue: dict[str, Any] = {k: item[k][:n] for k, n in _ISSUE_TEXT.items() if _str(item.get(k))}
        for k in ("line", "column"):
            if _int(item.get(k)) is not None:
                issue[k] = item[k]
        out.append(issue)
    return tuple(out)


def word_record(data: dict[str, Any], at: datetime | None = None) -> WordRecord | None:
    """The :class:`WordRecord` projected from a ``paper.word_exported`` event."""
    try:
        return WordRecord(
            ok=data.get("ok") is True,
            stage=_str(data.get("stage")) or "word",
            file=_str(data.get("file")),
            sha256=_str(data.get("sha256")),
            bytes=_int(data.get("bytes")) or 0,
            pandoc_version=_str(data.get("pandoc_version")),
            csl=_str(data.get("csl")),
            reference_doc=_str(data.get("reference_doc")) or "default",
            figure_converter=_str(data.get("figure_converter")),
            sources_sha256=_str(data.get("sources_sha256")),
            equations=_int(data.get("equations")) or 0,
            figures=_int(data.get("figures")) or 0,
            tables=_int(data.get("tables")) or 0,
            cited=_ids(data.get("cited")),
            layout_ignored=_int(data.get("layout_ignored")) or 0,
            timed_out=data.get("timed_out") is True,
            duration_ms=_int(data.get("duration_ms")),
            errors=_int(data.get("errors")) or 0,
            warnings=_int(data.get("warnings")) or 0,
            issues=_issues(data.get("issues")),
            at=at,
        )
    except ValueError:
        return None


def _on_word_exported(state: PapersState, event: Event) -> None:
    record = word_record(event.data, event.ts)
    if record is not None:
        _touch(state, event, {"last_word": record})


def _summary(event: Event, keys: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {k: event.data.get(k) for k in keys if k in event.data}
    out["at"] = event.ts.isoformat()
    return out


def _on_linted(state: PapersState, event: Event) -> None:
    _touch(state, event, {"last_lint": _summary(event, ("ok", "findings", "raw_numbers", "files"))})


def _on_cite_checked(state: PapersState, event: Event) -> None:
    keys = ("ok", "errors", "warnings", "todos", "cited")
    _touch(state, event, {"last_cite_check": _summary(event, keys)})


def _on_cite_support_checked(state: PapersState, event: Event) -> None:
    keys = (
        "job_id",
        "path",
        "sha256",
        "pairs",
        "supported",
        "partly_supported",
        "contradicted",
        "not_found",
        "cannot_check",
        "weak",
        "lowered",
        "calls",
        "cached",
        "skipped",
    )
    _touch(state, event, {"last_cite_support": _summary(event, keys)})


def _on_review_started(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    if paper is None:
        return
    round_no = _int(event.data.get("round")) or paper.review_round + 1
    _touch(state, event, {"review_round": max(paper.review_round, round_no)})


def _strs(value: Any) -> list[str]:
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def _on_reviewed(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    if paper is None:
        return
    data = event.data
    if data.get("aborted") is True or _int(data.get("round")) is None:
        _touch(state, event, {})
        return
    summary: dict[str, Any] = {
        "round": data["round"],
        "job_id": _str(data.get("job_id")),
        "blockers": _int(data.get("blockers")) or 0,
        "majors": _int(data.get("majors")) or 0,
        "minors": _int(data.get("minors")) or 0,
        "open_blockers": _strs(data.get("open_blockers")),
        "failed_reviewers": _strs(data.get("failed_reviewers")),
        "disputed": _strs(data.get("disputed")),
        "accepted": [],
        "accepted_reason": None,
        "accepted_sources_sha256": None,
        "sources_sha256": _str(data.get("sources_sha256")),
        "pdf_sha256": _str(data.get("pdf_sha256")),
        "path": _str(data.get("path")),
        "at": event.ts.isoformat(),
    }
    _touch(state, event, {"last_review": summary})


def _on_review_accepted(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    if paper is None:
        return
    round_no = _int(event.data.get("round"))
    reason = _str(event.data.get("reason"))
    last = paper.last_review
    if round_no == 0 and last is None:
        _touch(state, event, {"review_waived": {"reason": reason, "at": event.ts.isoformat()}})
        return
    if last is None or round_no != last.get("round"):
        _touch(state, event, {})
        return
    accepted = list(last.get("accepted") or [])
    for item in _strs(event.data.get("items")):
        if item in last.get("open_blockers", []) and item not in accepted:
            accepted.append(item)
    if _str(event.data.get("cause")):  # by Orange: the user's own reason stays
        reason = last.get("accepted_reason")
    update = {**last, "accepted": accepted, "accepted_reason": reason}
    sources = _str(event.data.get("sources_sha256"))
    if sources:
        update["accepted_sources_sha256"] = sources  # the round stands for these sources too
    _touch(state, event, {"last_review": update})


def _on_format_accepted(state: PapersState, event: Event) -> None:
    paper, gate = state.get(event.subject or ""), _str(event.data.get("gate"))
    if paper is None or gate is None:
        return
    accepted = {
        "reason": _str(event.data.get("reason")),
        "venue": _str(event.data.get("venue")),
        "names": _str(event.data.get("names")),
        "places": _strs(event.data.get("places")),
        "more": _int(event.data.get("more")),
        "at": event.ts.isoformat(),
    }
    _touch(state, event, {"format_accepted": {**(paper.format_accepted or {}), gate: accepted}})


def _on_ai_use(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    if paper is not None:
        _touch(state, event, {"ai_use_entries": paper.ai_use_entries + 1})


def _on_status_changed(state: PapersState, event: Event) -> None:
    data = event.data
    to = _str(data.get("to"))
    paper = state.get(event.subject or "")
    if to not in _STATUSES or paper is None:
        return
    update: dict[str, Any] = {"status": to, "status_before_cancel": None, "submitted_sources_sha256": None}
    if to == "cancelled":
        before = _str(data.get("status_before"))
        if before is None and paper.status == "archived":  # restored: back to what was cancelled
            before = paper.status_before_cancel
        update["status_before"] = before or _str(data.get("from"))
    elif to == "archived":
        update["status_before"] = _str(data.get("status_before")) or _str(data.get("from"))
        if update["status_before"] == "cancelled":
            update["status_before_cancel"] = _str(data.get("status_before_cancel")) or paper.status_before
    else:
        update["status_before"] = None
    if to == "submittable":
        update["submitted_sources_sha256"] = _str(data.get("sources_sha256"))
    _touch(state, event, update)


def _on_references_proposed(state: PapersState, event: Event) -> None:
    paper = state.get(event.subject or "")
    raw = event.data.get("proposals")
    if paper is None or not isinstance(raw, list):
        return
    known = {p.get("id") for p in paper.reference_proposals}
    added = []
    for item in raw:
        if not isinstance(item, dict) or not _str(item.get("id")) or item.get("id") in known:
            continue
        candidates = [c for c in item.get("candidates") or [] if isinstance(c, dict)]
        added.append(
            {
                "id": item["id"],
                "description": _str(item.get("description")) or "",
                "reason": _str(item.get("reason")) or "",
                "section": _str(item.get("section")),
                "job_id": _str(event.data.get("job_id")),
                "status": "pending",
                "candidates": candidates,
                "citekey": None,
            }
        )
    if added:
        _touch(state, event, {"reference_proposals": (*paper.reference_proposals, *added)})


def _on_reference_decided(state: PapersState, event: Event, status: str) -> None:
    paper = state.get(event.subject or "")
    pid = _str(event.data.get("proposal_id"))
    if paper is None or pid is None:
        return
    out = []
    for item in paper.reference_proposals:
        if item.get("id") == pid and item.get("status") == "pending":
            item = {**item, "status": status, "citekey": _str(event.data.get("citekey"))}
            if status == "accepted":
                item["accepted"] = _int(event.data.get("candidate"))
        out.append(item)
    _touch(state, event, {"reference_proposals": tuple(out)})


def _rows(state: PapersState) -> Iterator[EntityRow]:
    for paper in tuple(state.values()):
        yield EntityRow(
            kind="paper",
            id=paper.id,
            status=paper.status,
            revision=paper.revision,
            data={
                "title": paper.title,
                "type": paper.type.value,
                "paper_language": paper.paper_language,
                "venue": paper.venue,
                "dir": paper.dir,
            },
            updated_seq=paper.updated_seq,
        )


register_slice(
    SLICE_NAME,
    initial=PapersState,
    reducers={
        PAPER_CREATED: _on_created,
        PAPER_UPDATED: _on_updated,
        PAPER_OUTLINE_PROPOSED: _on_outline_proposed,
        PAPER_OUTLINE_CONFIRMED: lambda s, e: _touch(s, e, {"outline_sha256": _str(e.data.get("sha256"))}),
        PAPER_SECTION_WRITTEN: _on_section_written,
        PAPER_BUILT: _on_built,
        PAPER_WORD_EXPORTED: _on_word_exported,
        PAPER_LINTED: _on_linted,
        PAPER_CITE_CHECKED: _on_cite_checked,
        PAPER_CITE_SUPPORT_CHECKED: _on_cite_support_checked,
        PAPER_REVIEW_STARTED: _on_review_started,
        PAPER_REVIEWED: _on_reviewed,
        PAPER_REVIEW_ACCEPTED: _on_review_accepted,
        PAPER_FORMAT_ACCEPTED: _on_format_accepted,
        PAPER_AI_USE_RECORDED: _on_ai_use,
        PAPER_STATUS_CHANGED: _on_status_changed,
        PAPER_REFERENCES_PROPOSED: _on_references_proposed,
        PAPER_REFERENCE_ACCEPTED: lambda s, e: _on_reference_decided(s, e, "accepted"),
        PAPER_REFERENCE_DISMISSED: lambda s, e: _on_reference_decided(s, e, "dismissed"),
    },
    entity_rows=_rows,
)

from orange_core.papers.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
