"""The writing job (``JobKind.WRITE``; plan §5.11; ``docs/dev/WRITING.md`` part 2).

:func:`write_pipeline` is a durable pipeline like the explore pipelines
(:mod:`orange_core.explore.pipelines`, ARCHITECTURE.md §6): **flow and every gate are deterministic
code, only judgments are LLM calls**; one ``AgentCall`` is one ``ctx.step``; every event write
carries an idempotency key ``<job>:a<attempt>:<step>[:<item>]``; the job's report and its final
``job.progress`` are written before its state changes; pause / cancel are honoured at the
checkpoints between steps; a budget that runs out pauses the job.

Flow of one paper (``params.paper_id``):

1. **settings** — paper, ``paper.toml``, sections, routing of ``outliner`` / ``section_writer`` /
   ``latex_fixer`` (a routing problem fails the job before anything is asked), venue policy (a venue
   that prohibits AI-generated text is refused: ``papers.ai_text_prohibited``), job budget;
2. **evidence** — ``orange-values.tex`` from the ledger and the verified library (DEMO mode first
   seeds an empty library from the offline demo corpus); **materials** — the writing package of the
   paper's points (:func:`~orange_core.papers.pack.build_writing_pack`) and the venue's requirements;
3. **outline** — the outliner's draft is grounded (:func:`~orange_core.papers.outline.ground_outline`),
   written as ``outline.md`` / ``outline.json`` / ``claims.json`` (paper → ``outline_pending``), and a
   **blocking** inbox question asks the user to confirm it or say what to change. Nothing is drafted
   before the confirmation. A change request (or an edit of ``outline.md``) leads to a revised
   proposal and a new question (at most :data:`MAX_OUTLINE_ROUNDS`); an edited ``outline.md`` is read
   back and grounded again on confirmation;
4. **sections** — one ``section_writer`` call per section (abstract last), the deterministic checks of
   :mod:`~orange_core.papers.drafting`, at most one repair call, then a visible ``\\todo{}`` instead of
   whatever still fails; every saved section gets an AI-use entry;
5. **references** — works a section asked for (keyword descriptions) are searched (privacy:
   ``[literature] external_search``, keywords only by default), verified, and *proposed* to the user
   (``paper.references_proposed``); nothing is cited until the user accepts one;
6. **build** — the safe build (sanitizer, citation gate, lint-numbers, TeX) and a bounded compile-fix
   loop (:data:`MAX_FIX_ROUNDS`; the ``latex_fixer`` may change only section files, and its files
   pass the same checks);
7. **checks** — lint-numbers, the citation gate and the submittable gates are recorded, the report is
   written (``papers/<ID>/reports/<job>.md``) and the job completes. The paper's status follows from
   the service calls (``drafting`` → ``built`` on a successful build).

Text in the paper is written in the paper's ``paper_language``; the question and the report in the
workspace's ``agent_language``. Untrusted text inside prompts (materials, venue profile, titles of
works, the user's notes and edits, TeX log messages) is fenced (:func:`fence`) and labelled as data.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from orange_core.errors import BudgetExceeded, OrangeError
from orange_core.events import Actor, NewEvent
from orange_core.explore import events as xev
from orange_core.explore.pipelines import (
    LlmSpec,
    _cancel_job,
    _control,
    _join_question,
    _llm_step,
    _question_state,
    _record_literature_use,
    _set_job_state,
    _start_job,
    _write_progress,
)
from orange_core.explore.services import ExploreServices
from orange_core.i18n import t
from orange_core.jobs import JobCancelled, JobContext, JobPaused, JobState
from orange_core.literature import LiteratureError, count_literature_calls
from orange_core.literature.library import Library
from orange_core.papers import files as paper_files
from orange_core.papers.build import RECORDER_CODES
from orange_core.papers.drafting import (
    SectionContext,
    SectionIssue,
    Todos,
    check_section,
    clean_model_text,
    definition_spans,
    issues_text,
    raw_spans,
    section_body,
    settle_section,
)
from orange_core.papers.errors import PaperFileLink, TexEngineNotFound
from orange_core.papers.outline import (
    CLAIMS_FILE,
    OUTLINE_JSON,
    GroundingContext,
    Outline,
    claims_grounding_json,
    ground_outline,
    parse_outline_md,
    render_outline_md,
)
from orange_core.papers.scaffold import outline_md, section_file, section_title
from orange_core.papers.service import OUTLINE_STAGE_PREFIX, REPORTS_DIR, PaperService, outline_question
from orange_core.papers.states import InvalidPaperTransition, PaperStatus
from orange_core.papers.writing_schemas import LatexFix, OutlineDraft, SectionDraft, WriteParams, WriteResult
from orange_core.prompts import fence
from orange_core.runtime_api import QuestionCategory

__all__ = [
    "MAX_FIX_ROUNDS",
    "MAX_OUTLINE_ROUNDS",
    "MAX_REFERENCE_SEARCHES",
    "WRITE_ACTIVITY_KEYS",
    "WRITE_PHASES",
    "WRITING_ROLES",
    "check_outline_answer",
    "fence",
    "outline_answer_action",
    "report_stopped_write_job",
    "write_pipeline",
]

log = logging.getLogger(__name__)

WRITING_ROLES: tuple[str, ...] = ("outliner", "section_writer", "latex_fixer")
#: Outline proposals per job (the first one and the revisions the user asked for).
MAX_OUTLINE_ROUNDS = 4
#: Compile-fix rounds after the first build (each: one ``latex_fixer`` call and one more build).
MAX_FIX_ROUNDS = 3
#: Missing works searched per job (keyword descriptions from the sections).
MAX_REFERENCE_SEARCHES = 6
#: Characters of an existing section body the section writer is shown; a longer section is not rewritten
#: (the new body replaces the whole section, so a cut would lose the rest).
EXISTING_LIMIT = 20_000
#: Verified candidates proposed per missing work.
REFERENCE_CANDIDATES = 3
_MATERIAL_CHARS = 8_000
_MATERIALS_TOTAL = 24_000
_REFERENCES_SHOWN = 200
#: Stable ``job.progress`` phases of the write job (message ``explore.phase.<phase>``).
WRITE_PHASES: tuple[str, ...] = (
    "starting", "outlining", "waiting", "drafting", "references", "building", "fixing", "checking",
    "reporting", "blocked", "paused", "done",
)  # fmt: skip
#: ``agents[].activity_key`` values of the write job (message ``explore.activity.<key>``).
WRITE_ACTIVITY_KEYS: tuple[str, ...] = (
    "write_starting", "outlining", "waiting_outline", "writing_section", "repairing_section",
    "searching_references", "building", "fixing", "checking", "write_reporting",
)  # fmt: skip
_CONFIRM_WORDS = frozenset(
    {"confirm", "confirmed", "yes", "ok", "okay", "approve", "approved", "lgtm",
     "确认", "确定", "同意", "可以", "好", "好的", "没问题", "通过"}
)  # fmt: skip
#: Errors of the recorder check (and an engine without one): never handed to a model.
_RECORDER_CODES = frozenset({*RECORDER_CODES.values(), "inputs_unverified"})


class _Blocked(Exception):
    def __init__(self, reason: str, question_ids: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.question_ids = list(question_ids)


class _StepFailed(OrangeError):
    """A required LLM step of the writing job failed after its retries."""

    code = "papers.writing_step_failed"


# ============================================================================================
# pure helpers
# ============================================================================================


def _confirm_word(text: str) -> bool:
    return re.sub(r"[\s.!。！，,]+", " ", text.casefold()).strip() in _CONFIRM_WORDS


def outline_answer_action(answer: str | None, option_index: int | None) -> tuple[str, str]:
    """``("confirm", "")`` or ``("revise", note)`` for an answer to the outline question (options:
    0 confirm, 1 revise; an option may carry a note: ``"<option> — <note>"``). A free-text answer, or
    the confirm option with a note, confirms only when the text is a plain confirmation word;
    anything else is a change request (ask, don't guess: "Confirm — but drop C3" is not a
    confirmation)."""
    text = (answer or "").strip()
    if option_index in (0, 1):
        note = text.split(" — ", 1)[1].strip() if " — " in text else ""
        if option_index == 0 and (not note or _confirm_word(note)):
            return "confirm", ""
        return "revise", note
    if _confirm_word(text):
        return "confirm", ""
    return "revise", text


def check_outline_answer(papers: PaperService, question: Any, answer: str, option_index: int | None) -> None:
    """Refuse an answer to a writing job's outline question, before it is stored
    (``QuestionService.answer(check=…)``), when the venue's AI-use policy prohibits AI-generated text
    or its profile cannot be read (:meth:`PaperService.check_writing_policy`: both confirmations and
    change requests would resume the writing job), or when a "confirm" answer cannot be confirmed
    (:meth:`PaperService.check_outline_confirmable`: an empty ``outline.md`` or the untouched scaffold →
    ``papers.invalid_transition`` with ``details.reason = no_outline``; a linked one →
    ``papers.file_link``). The question stays open and the waiting job keeps waiting, so the answer is
    not used up. Any other question passes."""
    stage = str(getattr(question, "stage", None) or "")
    if not stage.startswith(OUTLINE_STAGE_PREFIX):
        return
    try:
        paper = papers.get(stage.removeprefix(OUTLINE_STAGE_PREFIX))
    except OrangeError:
        return
    papers.check_writing_policy(paper.id)
    if (
        outline_answer_action(answer, option_index)[0] == "confirm"
        and paper.status in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING)
    ):
        papers.check_outline_confirmable(paper.id)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _prompt_version(prompt_ref: str | None) -> tuple[str | None, str | None]:
    if not prompt_ref:
        return None, None
    pid, _, rest = prompt_ref.partition("@")
    return pid or None, rest.split("#", 1)[0] or None


def _locale_catalog(lang: str) -> str:
    return "zh-CN" if lang.lower().startswith("zh") else "en"


# ============================================================================================
# step functions (run inside ctx.step)
# ============================================================================================


def _papers(s: ExploreServices) -> PaperService:
    return PaperService(s.workspace, venues=s.venues)


def _available_figures(papers: PaperService, paper: Any) -> list[str]:
    """``figures/<file>`` paths a section may include: images in the paper's ``figures/`` or the
    workspace's ``results/figures/`` whose provenance is valid (figures come from code, D11c)."""
    from orange_core.papers.figures import check_figure
    from orange_core.papers.sanitize import FIGURE_EXTENSIONS

    out: list[str] = []
    inputs = papers.figure_inputs()
    for root in (papers.paper_dir(paper) / "figures", papers.ws.paths.results_figures):
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            written = f"figures/{path.name}"
            if written in out or not path.is_file() or not path.name.lower().endswith(FIGURE_EXTENSIONS):
                continue
            try:
                if check_figure(written, path, inputs=inputs, image_bytes=path.read_bytes()) is None:
                    out.append(written)
            except OSError:
                continue
    return out[:50]


def _sections_done_by(s: ExploreServices, paper: Any, job_id: str) -> list[str]:
    """Sections this job wrote in an earlier attempt that nobody changed since (a resumed job skips them)."""
    from orange_core.papers import events as pevents

    written: dict[str, str] = {}
    for event in s.workspace.events.effective_events():
        if event.type == pevents.PAPER_SECTION_WRITTEN and event.subject == paper.id:
            section = event.data.get("section")
            if not isinstance(section, str):
                continue
            if event.data.get("job_id") == job_id:
                written[section] = str(event.data.get("sha256"))
            else:
                written.pop(section, None)  # written again by someone else
    folder = s.workspace.paths.resolve_inside(paper.dir)
    done = []
    for section, sha in written.items():
        try:
            if hashlib.sha256((folder / f"sections/{section}.tex").read_bytes()).hexdigest() == sha:
                done.append(section)
        except OSError:
            continue
    return sorted(done)


def _w_settings(s: ExploreServices, params: WriteParams, job_id: str) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(params.paper_id)
    papers.read_toml(paper.id, actor=Actor.system("writing"))  # records a hand edit of paper.toml
    toml = papers.check_writable(paper.id, params.sections)
    policy, _ = papers.venue_policy(toml)
    for role in WRITING_ROLES:  # a routing problem fails the job before anything is asked
        s.require_priced_role(role)
    lang = toml.paper_language
    sections = [(name, section_title(name, lang)) for name in [*toml.sections, *toml.appendix]]
    names = [n for n, _ in sections]
    targets = [n for n in names if n in set(params.sections)] if params.sections else list(names)
    if params.budget is not None:
        status = s.budget.status("job", job_id)
        if status.limit_source != "set":
            s.budget.set_limit(
                "job", job_id, float(params.budget), s.workspace.config.budget.currency,
                actor=Actor.user(), idem=f"{job_id}:budget",
            )  # fmt: skip
    template = papers._template(toml).spec  # check_writable made sure that it can be used
    placement = list(getattr(policy, "disclosure_placement", []) or []) if policy else []
    return {
        "paper_id": paper.id,
        "dir": paper.dir,
        "title": toml.title,
        "type": toml.type.value,
        "language": lang,
        "locale": s.workspace.config.locale.agent_language,
        "venue": toml.venue,
        "keywords": list(toml.keywords),
        "points": list(toml.points),
        "sections": [list(x) for x in sections],
        "targets": targets,
        "environments": list(template.environments),
        "template_files": ["main.tex", *template.files],
        "figures": _available_figures(papers, paper),
        "disclosure_in_methods": "methods" in [str(getattr(p, "value", p)) for p in placement],
        "done": _sections_done_by(s, paper, job_id),
        "demo": bool(getattr(s, "demo", False)),
        "engine": params.engine,
        "timeout_s": params.timeout_s,
    }


async def _w_demo_library(s: ExploreServices) -> list[str]:
    from orange_core.papers.writing_demo import seed_demo_library

    return await seed_demo_library(s.literature, Library.for_workspace(s.workspace))


def _w_evidence(s: ExploreServices, paper_id: str) -> dict[str, Any]:
    papers = _papers(s)
    result = papers.values(paper_id, actor=Actor.system("writing"))
    values = [
        {"key": v.key, "text": v.text, "name": v.name, "split": v.split, "seed": v.seed, "run": v.run_id}
        for v in result.values
    ]
    citable = []
    for entry in Library.for_workspace(s.workspace).list():
        if not entry.citable:
            continue
        csl = entry.csl or {}
        authors = [
            a.get("family") or a.get("literal") or "" for a in csl.get("author") or [] if isinstance(a, dict)
        ]
        citable.append(
            {
                "citekey": entry.citekey,
                "title": entry.title,
                "year": entry.year,
                "authors": [a for a in authors if a][:3],
                "venue": csl.get("container-title") or "",
            }
        )
    return {"values": values, "citable": citable, "excluded_runs": result.excluded}


def _w_materials(s: ExploreServices, settings: dict[str, Any]) -> dict[str, Any]:
    from orange_core.papers.pack import build_writing_pack
    from orange_core.papers.render import render_venue

    cards: list[str] = []
    venue_text = ""
    warnings: list[str] = []
    points = list(settings["points"])
    if points:
        try:
            pack = build_writing_pack(s.workspace, points, venue=settings["venue"], venues=s.venues)
        except OrangeError as exc:
            warnings.append(exc.code)
        else:
            total = 0
            for pid in points:
                raw = pack.files.get(f"points/{pid}/card.md")
                if raw is None:
                    continue
                text = raw.decode("utf-8", "replace")[:_MATERIAL_CHARS]
                if total + len(text) > _MATERIALS_TOTAL:
                    warnings.append("materials_truncated")
                    break
                total += len(text)
                cards.append(text)
            req = pack.files.get("venue/requirements.md")
            venue_text = req.decode("utf-8", "replace") if req else ""
            warnings += [w.code for w in pack.manifest.warnings]
    if not venue_text and settings["venue"] and s.venues.has(settings["venue"]):
        try:
            venue_text = render_venue(
                s.venues.get(settings["venue"]), locale=_locale_catalog(settings["locale"]), outdated=[]
            )
        except Exception as exc:  # the profile is context; a broken one must not stop the job
            log.warning("cannot render the venue profile %s: %s", settings["venue"], exc)
    return {"cards": cards, "venue": venue_text[:_MATERIAL_CHARS], "warnings": sorted(set(warnings))}


def _grounding(settings: dict[str, Any], evidence: dict[str, Any]) -> GroundingContext:
    return GroundingContext(
        sections=[(n, h) for n, h in settings["sections"]],
        value_keys=[v["key"] for v in evidence["values"]],
        citable=[c["citekey"] for c in evidence["citable"]],
        figures=list(settings["figures"]),
    )


def _outline_from_text(text: str, settings: dict[str, Any], evidence: dict[str, Any], folder: Any) -> Outline:
    """The grounded outline of ``outline.md``: ``outline.json`` when it was written for exactly this
    text, else the text read back (:func:`parse_outline_md`) and grounded again."""
    try:
        data = json.loads(paper_files.read_text(folder, folder / OUTLINE_JSON))
        if isinstance(data, dict) and data.get("source_sha256") == _sha(text):
            return Outline.model_validate(data["outline"])
    except (OSError, ValueError, KeyError, PaperFileLink):  # a linked outline.json is not read
        pass
    lang = settings["language"]
    placeholders = [t("papers.outline.message", lang), t("papers.outline.evidence", lang)]
    draft = parse_outline_md(
        text, sections=[tuple(x) for x in settings["sections"]], placeholders=placeholders
    )
    return ground_outline(
        draft,
        _grounding(settings, evidence),
        paper_id=settings["paper_id"],
        title=settings["title"],
        language=lang,
    )


def _write_outline_files(folder: Any, outline: Outline, markdown: str) -> None:
    payload = {
        "generated_by": "Orange (writing job); the authority is outline.md",
        "source_sha256": _sha(markdown),
        "outline": outline.model_dump(mode="json"),
    }
    paper_files.write_text(
        folder, folder / OUTLINE_JSON, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    )
    claims = claims_grounding_json(outline)
    if claims is not None:
        paper_files.write_text(folder, folder / CLAIMS_FILE, claims)
    else:
        paper_files.remove_file(folder, folder / CLAIMS_FILE)


def _outline_answer_pending(s: ExploreServices, paper_id: str) -> dict[str, Any] | None:
    """The answer to an outline question of ``paper_id`` given after the paper's last outline
    proposal, when no job applied it yet (the job was paused or blocked between the answer and the
    revision): ``{"question_id", "answer", "option_index"}``."""
    from orange_core.papers import events as pevents

    stage = OUTLINE_STAGE_PREFIX + paper_id
    last: str | None = None
    for event in s.workspace.events.effective_events():
        if event.type == pevents.PAPER_OUTLINE_PROPOSED and event.subject == paper_id:
            last = None
        elif event.type == "question.answered" and event.subject:
            try:
                q = s.questions.get(event.subject)
            except OrangeError:
                continue
            if q.stage == stage:
                last = q.id
    if last is None:
        return None
    q = s.questions.get(last)
    return {"question_id": q.id, "answer": q.answer, "option_index": q.option_index}


def _read_outline(folder: Any, paper_id: str) -> str:
    """``outline.md`` as the job reads it: a missing or undecodable file is empty; a link is refused
    (:class:`~orange_core.papers.errors.PaperFileLink`: the job fails before its content can reach the
    outliner or the section writer)."""
    try:
        return paper_files.read_text(folder, folder / "outline.md", paper=paper_id)
    except (OSError, UnicodeDecodeError):
        return ""


def _w_outline_state(
    s: ExploreServices, settings: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(settings["paper_id"])
    folder = papers.paper_dir(paper)
    text = _read_outline(folder, paper.id)
    confirmed = paper.status not in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING)
    question = outline_question(s.questions, paper.id)
    out: dict[str, Any] = {
        "confirmed": confirmed,
        "proposed": paper.status == PaperStatus.OUTLINE_PENDING and bool(paper.outline_sha256),
        "question_id": question.id if question is not None else None,
        "markdown": text,
        "outline": None,
        "counts": {},
        # an outline the author wrote before any proposal: the outliner starts from it
        "user_draft": paper.status == PaperStatus.DRAFT
        and bool(text.strip())
        and text != outline_md(papers.read_toml(paper.id, sync=False)),
    }
    if out["proposed"]:
        out["counts"] = _outline_from_text(text, settings, evidence, folder).counts()
        if question is None:
            out["answered"] = _outline_answer_pending(s, paper.id)
    if confirmed:
        outline = _outline_from_text(text, settings, evidence, folder)
        _write_outline_files(folder, outline, text)
        out["outline"] = outline.model_dump(mode="json")
    return out


def _w_record_outline(
    s: ExploreServices,
    settings: dict[str, Any],
    evidence: dict[str, Any],
    payload: dict[str, Any],
    revision: bool,
    job_id: str,
    idem: str,
    seen_sha256: str | None = None,
) -> dict[str, Any]:
    """Ground the outliner's draft, write it as ``outline.md`` (``propose_outline``) and record the AI
    use. ``seen_sha256``: the SHA-256 of the ``outline.md`` the job read before the outliner call; when
    the file changed meanwhile (the user saved an edit), nothing is written and the result is
    ``{"changed": True, "markdown": <the user's text>}``: the job starts the outliner again from it."""
    from orange_core.errors import ConflictError

    papers = _papers(s)
    pid, lang = settings["paper_id"], settings["language"]
    outline = ground_outline(
        payload["output"],
        _grounding(settings, evidence),
        paper_id=pid,
        title=settings["title"],
        language=lang,
    )
    intro = t("papers.writing.outline.intro", lang, paper=pid)
    markdown = render_outline_md(outline, intro=intro)
    try:
        paper = papers.propose_outline(
            pid, markdown, actor=Actor.agent("outliner"), idem=idem, expected_sha256=seen_sha256
        )
    except ConflictError:
        return {"changed": True, "markdown": _read_outline(papers.paper_dir(papers.get(pid)), pid)}
    _write_outline_files(papers.paper_dir(paper), outline, markdown)
    prompt_id, version = _prompt_version(payload.get("prompt_ref"))
    papers.record_ai_use(
        pid,
        target="outline",
        ref="outline.md",
        model=payload.get("model") or "unknown",
        action="revised" if revision else "generated",
        prompt_id=prompt_id,
        prompt_version=version,
        note=f"writing job {job_id}",
        actor=Actor.agent("outliner"),
        entry_id=f"aiu_{hashlib.sha256(idem.encode()).hexdigest()[:24]}",
    )
    return {"outline": outline.model_dump(mode="json"), "sha": _sha(markdown), "counts": outline.counts()}


def _w_ask_outline(
    s: ExploreServices, settings: dict[str, Any], counts: dict[str, int], job_id: str, idem: str
) -> dict[str, Any]:
    pid, locale = settings["paper_id"], settings["locale"]
    q = s.questions.ask(
        t(
            "papers.writing.question.text",
            locale,
            paper=pid,
            title=settings["title"],
            file=f"{settings['dir']}/outline.md",
            grounded=int(counts.get("grounded", 0)),
            weakened=int(counts.get("weakened", 0)),
            dropped=int(counts.get("dropped", 0)),
        ),
        t("papers.writing.question.why", locale),
        options=[t("papers.writing.question.confirm", locale), t("papers.writing.question.revise", locale)],
        category=QuestionCategory.OTHER,
        job_id=job_id,
        stage=OUTLINE_STAGE_PREFIX + pid,
        asked_by="outliner",
        idem=idem,
    )
    return {"id": q.id}


def _w_apply_outline_answer(
    s: ExploreServices, settings: dict[str, Any], evidence: dict[str, Any], answer: dict[str, Any]
) -> dict[str, Any]:
    """Apply the answer to the outline question: confirm (``confirmed``) or a change request
    (``feedback``, and the ``markdown`` the next proposal is based on). A "confirm" of an outline that
    cannot be confirmed — ``outline.md`` emptied, or put back to the scaffold, after the question was
    answered — is a change request without a note (``no_outline``): the outliner proposes again and a
    new question is asked, the job does not fail."""
    papers = _papers(s)
    paper = papers.get(settings["paper_id"])
    papers.check_writing_policy(paper.id)
    folder = papers.paper_dir(paper)
    text = _read_outline(folder, paper.id)
    action, note = outline_answer_action(answer.get("answer"), answer.get("option_index"))
    confirmed = paper.status not in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING)
    if not confirmed and action == "confirm":
        # the user's own answer (only users answer blocking questions): applied once, also when the
        # answer route already applied it
        try:
            papers.confirm_outline_answer(paper.id, actor=Actor.user("inbox"))
        except InvalidPaperTransition as exc:
            if exc.details.get("reason") != "no_outline":
                raise
            return {"confirmed": False, "feedback": "", "markdown": text, "no_outline": True}
        confirmed = True
    if not confirmed:
        return {"confirmed": False, "feedback": note, "markdown": text}
    outline = _outline_from_text(text, settings, evidence, folder)
    _write_outline_files(folder, outline, text)
    return {"confirmed": True, "outline": outline.model_dump(mode="json")}


def _w_section_input(s: ExploreServices, settings: dict[str, Any], name: str) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(settings["paper_id"])
    papers.check_writing_policy(paper.id)
    folder = papers.paper_dir(paper)
    try:  # a linked section file is refused (papers.file_link): its content never reaches the model
        text = paper_files.read_text(folder, folder / f"sections/{name}.tex", paper=paper.id)
    except (OSError, UnicodeDecodeError):
        text = ""
    scaffold = text == section_file(paper.id, name, settings["language"])
    # the body only: the job writes the header comment, the heading and the disclosure itself
    existing = "" if scaffold else section_body(text)
    # a section longer than the model is shown is not rewritten: shown cut, the new body would lose the rest
    too_long = len(existing) > EXISTING_LIMIT
    return {
        "existing": "" if too_long else existing,
        "too_long": too_long,
        "revision": bool(text.strip()) and not scaffold,
        "author_raw": dict(raw_spans(text)),
        "author_defs": dict(definition_spans(text)),
        # the text the model call is based on: the save step never writes over a later edit
        "sha256": _sha(text),
    }


def _section_context(
    s: ExploreServices,
    settings: dict[str, Any],
    name: str,
    author_raw: dict[str, int] | None = None,
    author_defs: dict[str, int] | None = None,
) -> SectionContext:
    papers = _papers(s)
    values = papers.values(settings["paper_id"], write=False).by_key()
    return SectionContext(
        file=f"sections/{name}.tex",
        values=values,
        library=Library.for_workspace(s.workspace).list(),
        environments=list(settings["environments"]),
        figures=set(settings["figures"]),
        # numbers the author asserted by hand in the file before the job changed it (read in the
        # step before the model call, so a second execution sees the same): kept, never added
        author_raw=Counter(author_raw or {}),
        author_defs=Counter(author_defs or {}),  # the author's definitions, read in the same step
    )


def _raw_removed(ctx: SectionContext, text: str) -> int:
    """How many of the author's ``\\orangeraw{…}`` spans a model's text no longer has."""
    return sum((ctx.author_raw - raw_spans(text)).values())


def _w_check(
    s: ExploreServices,
    settings: dict[str, Any],
    name: str,
    body: str,
    author_raw: dict[str, int],
    author_defs: dict[str, int] | None = None,
) -> dict[str, Any]:
    ctx = _section_context(s, settings, name, author_raw, author_defs)
    issues = check_section(clean_model_text(body), ctx)
    return {"issues": [i.model_dump(mode="json") for i in issues]}


def _todos(lang: str) -> Todos:
    return Todos(
        citation=t("papers.writing.todo.citation", lang),
        number=t("papers.writing.todo.number", lang),
        unsafe=t("papers.writing.todo.unsafe", lang),
    )


def _compose(settings: dict[str, Any], name: str, heading: str, body: str, job_id: str) -> str:
    lang = settings["language"]
    comment = t(
        "papers.writing.section_comment", lang, paper=settings["paper_id"], section=heading, job=job_id
    )
    lines = [f"% {line}" for line in comment.splitlines()]
    if name != "abstract":
        lines.append(f"\\section{{{heading}}}\\label{{sec:{name}}}")
    lines.append("")
    if settings.get("disclosure_in_methods") and name in ("method", "methods"):
        body = re.sub(r"\n*\\orangedisclosure\s*\Z", "\n", body)  # added once, below
    text = "\n".join(lines) + "\n" + body.rstrip("\n") + "\n"
    if settings.get("disclosure_in_methods") and name in ("method", "methods"):
        text += "\n\\orangedisclosure\n"  # the venue wants the AI-use statement in the method section
    return text


def _ai_use_entries(meta: dict[str, Any], note: str) -> list[dict[str, Any]]:
    """The AI-use entries of a saved section: one per model whose text it holds — the model that wrote
    the draft and, when another model served the repair call (a fallback), that one too."""
    prompt_id, version = _prompt_version(meta.get("prompt_ref"))
    entries = [
        {
            "model": meta.get("model") or "unknown",
            "prompt_id": prompt_id,
            "prompt_version": version,
            "action": "revised" if meta.get("revision") else "generated",
            "note": note,
        }
    ]
    repair = meta.get("repair") or {}
    if meta.get("repaired") and (repair.get("model") or "unknown") != entries[0]["model"]:
        rid, rversion = _prompt_version(repair.get("prompt_ref"))
        entries.append(
            {
                "model": repair.get("model") or "unknown",
                "prompt_id": rid,
                "prompt_version": rversion,
                "action": "revised",
                "note": note.split(";", 1)[0] + "; the repair after Orange's checks",
            }
        )
    return entries


def _w_save_section(
    s: ExploreServices,
    settings: dict[str, Any],
    name: str,
    body: str,
    meta: dict[str, Any],
    job_id: str,
    idem: str,
) -> dict[str, Any]:
    """Check, compose and save one section. When the author changed the file after the input step
    read it (``meta["sha256"]``), nothing is written: the result says ``changed`` and the author's
    text stays."""
    from orange_core.errors import ConflictError

    papers = _papers(s)
    lang = settings["language"]
    heading = dict((n, h) for n, h in settings["sections"]).get(name, name)
    ctx = _section_context(s, settings, name, meta.get("author_raw"), meta.get("author_defs"))
    todos = _todos(lang)
    checked = settle_section(clean_model_text(body), ctx, todos)
    text = _compose(settings, name, heading, checked.text, job_id)
    if check_section(text, ctx):  # never: the parts passed; the composed file is checked anyway
        text = _compose(settings, name, heading, todos.tex("unsafe") + "\n", job_id)
        checked.replaced = True
    raw_removed = _raw_removed(ctx, text)
    note = f"writing job {job_id}"
    if meta.get("repaired"):
        note += "; repaired once after Orange's checks"
    if checked.neutralized:
        note += f"; {checked.neutralized} construct(s) replaced by a to-do marker"
    if raw_removed:
        note += f"; {raw_removed} number(s) the author asserted with \\orangeraw removed"
    try:
        papers.write_section(
            settings["paper_id"],
            name,
            text,
            actor=Actor.agent("section_writer"),
            ai_use=_ai_use_entries(meta, note),
            idem=idem,
            job_id=job_id,
            needed_references=meta.get("needed_references") or [],
            expected_sha256=meta.get("sha256"),
        )
    except ConflictError:
        # the author edited the section while the model was writing it: their text is kept
        return {"section": name, "changed": True}
    return {
        "section": name,
        "issues": len(checked.issues),
        "repaired": bool(meta.get("repaired")),
        "neutralized": checked.neutralized,
        "replaced": checked.replaced,
        "todos": text.count("\\todo{"),
        "raw_removed": raw_removed,
    }


def _candidate(result: Any) -> dict[str, Any]:
    work = result.work
    data = work.model_dump(mode="json", exclude_none=True)
    data.pop("abstract", None)  # abstracts are publisher text: not copied into the event log
    return {
        "key": work.key,
        "title": work.title,
        "year": work.year,
        "venue": work.venue,
        "authors": [a.display_name for a in work.authors[:5]],
        "doi": work.ids.doi,
        "arxiv": work.ids.arxiv,
        "work": data,
        "verification": result.record().model_dump(mode="json"),
    }


async def _w_lookup_reference(
    s: ExploreServices, need: dict[str, Any], usage: dict[str, Any]
) -> dict[str, Any]:
    """Search one missing work (the description leaves the machine reduced to keywords in the default
    privacy mode), verify the hits, return the verified ones not yet in the library."""
    library = Library.for_workspace(s.workspace)
    known: set[str] = set()
    for entry in library.list():
        work = entry.to_work()
        if work is not None:
            known.update(work.aliases())
    with count_literature_calls() as calls:
        try:
            found = await s.literature.search(need["description"], limit=8)
        except LiteratureError as exc:
            result: dict[str, Any] = {"error": exc.code, "candidates": []}
        else:
            candidates: list[dict[str, Any]] = []
            for work in found.works:
                if len(candidates) >= REFERENCE_CANDIDATES:
                    break
                if set(work.aliases()) & known:
                    continue
                try:
                    checked = await s.literature.verify_reference(
                        title=work.title,
                        doi=work.ids.doi,
                        arxiv=work.ids.arxiv,
                        dblp=work.ids.dblp,
                        pmid=work.ids.pmid,
                        # an OpenReview id is checked through the title: only when nothing else identifies it
                        openreview=work.ids.openreview
                        if not (work.ids.doi or work.ids.arxiv or work.ids.dblp or work.ids.pmid)
                        else None,
                        authors=[a.display_name for a in work.authors[:5]] or None,
                        year=work.year,
                    )
                except LiteratureError:
                    continue
                if checked.verified and checked.work is not None:
                    candidates.append(_candidate(checked))
            result = {"outgoing": found.outgoing_query, "candidates": candidates}
    await _record_literature_use(s, calls, usage)
    return result


def _w_needs(s: ExploreServices, paper_id: str, job_id: str) -> list[dict[str, Any]]:
    """The works the sections of this job asked for (recorded with ``paper.section_written``, also by
    an earlier attempt of the job: a resumed attempt skips those sections), minus the ones this job
    already proposed; in section order of writing, without duplicates."""
    from orange_core.papers import events as pevents

    by_section: dict[str, list[dict[str, Any]]] = {}
    proposed: set[str] = set()
    for event in s.workspace.events.effective_events():
        if event.subject != paper_id:
            continue
        if event.type == pevents.PAPER_SECTION_WRITTEN:
            section = event.data.get("section")
            if not isinstance(section, str):
                continue
            if event.data.get("job_id") != job_id:
                by_section.pop(section, None)  # written again by someone else
                continue
            needs = event.data.get("needed_references") or []
            by_section.pop(section, None)
            by_section[section] = [
                {"description": str(n.get("description") or ""), "reason": str(n.get("reason") or ""),
                 "section": section}
                for n in needs if isinstance(n, dict)
            ]  # fmt: skip
        elif event.type == pevents.PAPER_REFERENCES_PROPOSED and event.data.get("job_id") == job_id:
            for item in event.data.get("proposals") or []:
                if isinstance(item, dict):
                    proposed.add(str(item.get("description") or "").casefold())
    out: list[dict[str, Any]] = []
    seen = set(proposed)
    for needs in by_section.values():
        for need in needs:
            desc = " ".join(need["description"].split())[:200]
            if desc and desc.casefold() not in seen:
                seen.add(desc.casefold())
                out.append({**need, "description": desc, "reason": need["reason"][:300]})
    return out


def _w_propose(
    s: ExploreServices, settings: dict[str, Any], proposals: list[dict[str, Any]], job_id: str, idem: str
) -> list[dict[str, Any]]:
    items = _papers(s).propose_references(
        settings["paper_id"], proposals, job_id=job_id, actor=Actor.agent("section_writer"), idem=idem
    )
    return [
        {"id": i["id"], "description": i["description"], "candidates": len(i["candidates"])} for i in items
    ]


def _issue_json(issue: Any) -> dict[str, Any]:
    out = {
        "code": issue.code,
        "stage": issue.stage,
        "file": issue.file,
        "line": issue.line,
        "token": issue.token,
        "key": issue.key,
        "detail": issue.detail,
        "message": (issue.message or "")[:300] or None,
    }
    return {k: v for k, v in out.items() if v is not None}


def _w_build(s: ExploreServices, settings: dict[str, Any], idem: str) -> dict[str, Any]:
    from orange_core.papers.errors import BuildRunning

    try:
        result = _papers(s).build(
            settings["paper_id"],
            engine=settings["engine"],
            timeout_s=settings["timeout_s"],
            actor=Actor.system("writing"),
            idem=idem,
        )
    except TexEngineNotFound as exc:
        return {"ok": False, "no_tex": True, "tried": exc.details.get("tried"), "errors": []}
    except BuildRunning:
        return {"ok": False, "busy": True, "errors": []}
    return {
        "ok": result.ok,
        "stage": result.stage,
        "pdf": result.pdf,
        "pages": result.pages,
        "errors": [_issue_json(e) for e in result.errors[:30]],
        "warnings": len(result.warnings),
        "todos": result.todos,
        "undefined_citations": result.undefined_citations,
        "undefined_references": result.undefined_references,
    }


def _w_fix_files(
    s: ExploreServices, settings: dict[str, Any], files: list[str], *, check_policy: bool = True
) -> dict[str, str]:
    """The section files the compile fixer is given (a linked or unreadable one is left out). In a
    writing job (``check_policy=True``), re-checks the venue policy and raises on a block; in a
    review job (``check_policy=False``), returns ``{"blocked": reason}`` so no fixer call runs."""
    papers = _papers(s)
    paper = papers.get(settings["paper_id"])
    if check_policy:
        papers.check_writing_policy(paper.id)
    elif blocked := papers.writing_policy_block(paper.id):
        return {"blocked": blocked}
    folder = papers.paper_dir(paper)
    out: dict[str, str] = {}
    for rel in files:
        try:
            out[rel] = paper_files.read_text(folder, folder / rel)
        except (OSError, UnicodeDecodeError, PaperFileLink):
            continue
    return out


def _w_apply_fix(
    s: ExploreServices,
    settings: dict[str, Any],
    payload: dict[str, Any],
    allowed: list[str],
    current: dict[str, str],
    job_id: str,
    idem: str,
    *,
    check_policy: bool = True,
) -> dict[str, Any]:
    """Save the fixer's files: only the section files it was given, each through the same checks as a
    written section (an unsafe file is rejected and the old one kept), and only over the text the fixer
    was given (a file the author changed meanwhile is kept: ``changed_by_author``). When the venue
    policy blocks writing (a ban that arrived during the fixer call): raises in a writing job
    (``check_policy=True``), or rejects every file with ``reason = <block>`` without writing in a
    review job (``check_policy=False``)."""
    from orange_core.errors import ConflictError

    papers = _papers(s)
    if check_policy:
        papers.check_writing_policy(settings["paper_id"])
    elif blocked := papers.writing_policy_block(settings["paper_id"]):
        items = (payload.get("output") or {}).get("files") or []
        rejected = [
            {"file": str(item.get("file") or "").strip()[:80], "reason": blocked}
            for item in items
        ] or [{"file": rel, "reason": blocked} for rel in allowed]
        return {"changed": [], "rejected": rejected, "neutralized": 0}
    lang = settings["language"]
    changed, rejected = [], []
    neutralized = 0
    prompt_id, version = _prompt_version(payload.get("prompt_ref"))
    for k, item in enumerate((payload.get("output") or {}).get("files") or []):
        rel = str(item.get("file") or "").strip()
        if rel not in allowed:
            rejected.append({"file": rel[:80], "reason": "not_allowed"})
            continue
        name = rel.removeprefix("sections/").removesuffix(".tex")
        text = str(item.get("text") or "").replace("\r\n", "\n")
        text = clean_model_text(text) if text.lstrip().startswith("```") else text.rstrip("\n") + "\n"
        if text == current.get(rel):
            continue
        before = current.get(rel) or ""
        ctx = _section_context(s, settings, name, dict(raw_spans(before)), dict(definition_spans(before)))
        checked = settle_section(text, ctx, _todos(lang))
        if checked.replaced:
            rejected.append({"file": rel, "reason": "unsafe"})
            continue
        if _raw_removed(ctx, checked.text):
            # a compile fix never drops a number the author asserted by hand: refused, old file kept
            rejected.append({"file": rel, "reason": "author_raw_removed"})
            continue
        try:
            papers.write_section(
                settings["paper_id"],
                name,
                checked.text,
                actor=Actor.agent("latex_fixer"),
                ai_use={
                    "model": payload.get("model") or "unknown",
                    "prompt_id": prompt_id,
                    "prompt_version": version,
                    "action": "revised",
                    "note": f"writing job {job_id}: compile fix",
                },
                idem=f"{idem}:{k}",
                job_id=job_id,
                # the text the fixer was given: an edit the author saved meanwhile is never overwritten
                expected_sha256=_sha(current.get(rel) or ""),
            )
        except ConflictError:
            rejected.append({"file": rel, "reason": "changed_by_author"})
            continue
        neutralized += checked.neutralized
        changed.append(rel)
    return {"changed": changed, "rejected": rejected, "neutralized": neutralized}


def _w_checks(s: ExploreServices, settings: dict[str, Any]) -> dict[str, Any]:
    papers = _papers(s)
    pid = settings["paper_id"]
    lint = papers.lint_numbers(pid, actor=Actor.system("writing"))
    cite = papers.cite_check(pid, actor=Actor.system("writing"))
    gates = papers.gates(pid)
    paper = papers.get(pid)
    return {
        "lint": {"ok": lint.ok, "findings": len(lint.findings), "raw": len(lint.raw)},
        "cite": {"ok": cite.ok, "errors": cite.errors, "warnings": cite.warnings, "todos": cite.todos,
                 "cited": len(cite.cited)},
        "gates": gates,
        "status": paper.status,
        "ai_use": paper.ai_use_entries,
    }  # fmt: skip


def _write_report(s: ExploreServices, settings: dict[str, Any], job_id: str, text: str) -> str:
    """Write the report of a writing or review job, ``papers/<ID>/reports/<job>.md`` (atomically and
    ``fsync``-ed, never through a link: :mod:`~orange_core.papers.files`); returns its
    workspace-relative path. ``reports/`` is a folder Orange makes: one that is a link (wherever it
    points), or a report file that is one, is refused (``papers.file_link``) and nothing is written."""
    papers = _papers(s)
    paper = papers.get(settings["paper_id"])
    folder = papers.paper_dir(paper)
    reports = folder / REPORTS_DIR
    paper_files.check_folder(folder, reports, paper=paper.id)
    paper_files.write_text(folder, reports / f"{job_id}.md", text, paper=paper.id)
    return f"{settings['dir']}/{REPORTS_DIR}/{job_id}.md"


def _w_report(
    s: ExploreServices, settings: dict[str, Any], job_id: str, payload: dict[str, Any], idem: str
) -> str:
    from orange_core.papers.writing_report import render_write_report

    text = render_write_report(settings, job_id, payload)
    rel = _write_report(s, settings, job_id, text)  # never through a link (papers.file_link)
    s.workspace.commit(
        NewEvent(
            type=xev.REPORT_GENERATED,
            actor=Actor.agent("reporter"),
            subject=job_id,
            data={"path": rel, "sha256": _sha(text), "job_id": job_id, "points": 0, "kind": "write",
                  "paper_id": settings["paper_id"]},
            idem=idem,
        )
    )  # fmt: skip
    return rel


# ============================================================================================
# run context
# ============================================================================================


@dataclass
class _Acc:
    settings: dict[str, Any] = field(default_factory=dict)
    outline_rounds: int = 0
    outline_counts: dict[str, int] = field(default_factory=dict)
    question_ids: list[str] = field(default_factory=list)
    sections: list[dict[str, Any]] = field(default_factory=list)
    failed_sections: list[str] = field(default_factory=list)
    too_long_sections: list[str] = field(default_factory=list)
    changed_sections: list[str] = field(default_factory=list)
    """Sections the author edited while the model wrote them (not saved: the edit is kept)."""
    needed: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, Any]] = field(default_factory=list)
    lookups_failed: int = 0
    builds: list[dict[str, Any]] = field(default_factory=list)
    fixes: list[dict[str, Any]] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)
    done_count: int = 0
    fix_round: int = 0
    started_at: str | None = None


class _WriteRun:
    def __init__(self, ctx: JobContext, s: ExploreServices, params: WriteParams) -> None:
        self.ctx = ctx
        self.s = s
        self.params = params
        self.job_id = params.job_id
        self.attempt = 0
        self.has_job = False
        self.acc = _Acc()

    @property
    def prefix(self) -> str:
        return f"{self.job_id}:a{self.attempt}"

    def idem(self, *parts: Any) -> str:
        return ":".join([self.prefix, *(str(p) for p in parts)])

    async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return await self.ctx.step(name, fn, *args, **kwargs)

    @property
    def locale(self) -> str:
        return str(self.acc.settings.get("locale") or "en")

    @property
    def language(self) -> str:
        return str(self.acc.settings.get("language") or "en")

    async def start(self) -> dict[str, Any]:
        info = await self.step("write:start", _start_job, self.s, self.job_id)
        self.attempt = int(info["attempt"])
        self.has_job = bool(info["has_job"])
        return info

    async def set_state(
        self, name: str, state: JobState, reason: str | None = None, error: str | None = None
    ) -> None:
        if self.has_job:
            await self.step(
                name, _set_job_state, self.s, self.job_id, state.value, reason, error, self.idem(name)
            )

    def agent(self, role: str, activity: str, **args: str | int) -> dict[str, Any]:
        clean = {k: v for k, v in args.items() if isinstance(v, str | int) and not isinstance(v, bool)}
        return {
            "role": role,
            "activity": t(f"explore.activity.{activity}", self.locale, **clean),
            "activity_key": activity,
            "args": clean,
        }

    async def progress(
        self, name: str, phase: str, *, agents: Sequence[dict[str, Any]] = (), verdict: str = "continue"
    ) -> None:
        if not self.has_job:
            return
        acc = self.acc
        data: dict[str, Any] = {
            "round": acc.fix_round,
            "max_rounds": MAX_FIX_ROUNDS,
            "phase": phase,
            "agents": list(agents),
            "paper_id": acc.settings.get("paper_id") or self.params.paper_id,
            "sections_total": len(acc.settings.get("targets") or []),
            "sections_done": acc.done_count,
            "verdict": verdict,
        }
        last_build = acc.builds[-1] if acc.builds else {}
        if last_build.get("no_tex"):
            data["no_tex"] = True
        await self.step(
            f"{name}:progress:{phase}",
            _write_progress,
            self.s,
            self.job_id,
            data,
            self.idem(name, "progress", phase),
        )

    async def control(self, name: str) -> None:
        await self.ctx.checkpoint()
        control = await self.step(name, _control, self.s, self.job_id)
        if control == "pause":
            raise JobPaused("pause requested")
        if control == "cancel":
            raise JobCancelled("cancel requested")

    async def llm(
        self, name: str, role: str, prompt_id: str, vars: dict[str, Any], output: type[BaseModel]
    ) -> dict[str, Any]:
        spec = LlmSpec(
            role=role,
            prompt_id=prompt_id,
            vars=vars,
            output_type=output,
            stage="writing",
            idem=self.idem(name),
            job_id=self.job_id,
            language=self.language,
        )
        return await self.step(name, _llm_step, self.s, spec)


# ============================================================================================
# prompt inputs (pure, from step results)
# ============================================================================================


def _paper_block(st: dict[str, Any]) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    lang, kind = st["language"], st["type"]
    type_label = t("papers.type." + kind, "en")
    language_label = t("papers.language." + lang, "en")
    lines = [
        f"Id: {st['paper_id']}",
        f"Title: {fence(st['title'], limit=500)}",
        f"Type: {kind} ({type_label})",
        f"Language: {language_label}",
        f"Venue: {fence(st['venue'], limit=120)}",
        "Keywords: " + fence(", ".join(st["keywords"]), limit=400),
        "Research points: " + (", ".join(st["points"]) or "none"),
    ]
    if st["type"] != "empirical":
        lines.append(
            "This paper type needs no ledger values; its claims rest on verified citations and arguments."
        )
    return "\n".join(lines)


def _sections_block(st: dict[str, Any]) -> str:
    return "\n".join(f"- {n}: {h}" for n, h in st["sections"])


def _evidence_block(evidence: dict[str, Any]) -> str:
    values = evidence["values"]
    if not values:
        return (
            "No ledger values: no run linked to this paper is marked for the paper (write no result numbers)."
        )
    lines = []
    for v in values:
        # metric names, splits and units come from the user's metrics.json: untrusted text
        meta = "; ".join(x for x in (fence(v.get("name"), limit=120, empty=""),
                                     f"split {fence(v['split'], limit=60)}" if v.get("split") else None,
                                     f"seed {v['seed']}" if v.get("seed") is not None else None,
                                     f"run {v['run']}") if x)  # fmt: skip
        lines.append(f"- \\ov{{{v['key']}}} = {fence(v['text'], limit=80)} ({meta})")
    return "\n".join(lines)


def _references_block(evidence: dict[str, Any]) -> str:
    items = evidence["citable"][:_REFERENCES_SHOWN]
    if not items:
        return "No verified references in the library yet (cite nothing; describe needed works instead)."
    lines = []
    for c in items:
        meta = ", ".join(
            str(x) for x in (c.get("year"), "; ".join(c.get("authors") or []), c.get("venue")) if x
        )
        lines.append(
            f"- [@{c['citekey']}] {fence(c.get('title'), limit=300)}"
            + (f" ({fence(meta, limit=200)})" if meta else "")
        )
    return "\n".join(lines)


def _figures_block(st: dict[str, Any]) -> str:
    return "\n".join(f"- {fence(f, limit=200)}" for f in st["figures"]) or "none (do not include figures)"


def _materials_block(mat: dict[str, Any]) -> str:
    return fence("\n\n---\n\n".join(mat["cards"]), empty="none (no research points are linked to this paper)")


def _outline_summary(outline: dict[str, Any]) -> str:
    lines = [f"Main message: {fence(outline.get('summary'), limit=800)}"]
    for plan in outline.get("sections") or []:
        lines.append(f"- {plan['name']} ({plan['heading']}): {fence(plan.get('goal'), limit=600, empty='-')}")
    return "\n".join(lines)


def _plan_block(outline: dict[str, Any], name: str, heading: str) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    plan = next((p for p in outline.get("sections") or [] if p.get("name") == name), {})
    lines = [f"Name: {name}", f"Heading: {heading}", f"Goal: {fence(plan.get('goal'), limit=600, empty='-')}"]
    points = plan.get("points") or []
    if points:
        lines.append("Points:")
        lines += [f"- {fence(p, limit=300)}" for p in points]
    wanted = set(plan.get("claims") or [])
    claims = [c for c in outline.get("claims") or [] if c.get("status") != "dropped"
              and (c.get("id") in wanted or c.get("section") == name)]  # fmt: skip
    if claims:
        lines.append("Claims of this section (make them, with their support, and no stronger ones):")
        for c in claims:
            support = ", ".join(
                {"ledger": f"\\ov{{{x['ref']}}}", "citation": f"[@{x['ref']}]", "figure": f"figure {x['ref']}",
                 "section": f"argued in {x['ref']}"}[x["kind"]]
                for x in c.get("support") or []
            )  # fmt: skip
            lines.append(
                f"- {c['id']} ({c['kind']}): {fence(c['text'], limit=600)}"
                + (f" — support: {support}" if support else "")
            )
    return "\n".join(lines)


def _numbered(text: str) -> str:
    return "\n".join(f"{n:4d}| {line}" for n, line in enumerate(text.splitlines(), start=1))


# ============================================================================================
# phases
# ============================================================================================


async def _wait_outline(run: _WriteRun, qid: str, name: str) -> dict[str, Any] | None:
    s = run.s
    state = await run.step(f"{name}:check", _question_state, s, qid)
    if state is None or state["status"] == "cancelled":
        return None
    if state["status"] == "answered":
        return state
    if run.has_job and run.job_id not in (state.get("job_ids") or []):
        await run.step(f"{name}:join", _join_question, s, qid, run.job_id, run.idem(name, "join"))
    await run.progress(name, "waiting", agents=[run.agent("outliner", "waiting_outline", question_id=qid)],
                       verdict="blocked")  # fmt: skip
    await run.set_state(f"{name}:waiting", JobState.WAITING_INPUT, f"question:{qid}")
    answer = await run.ctx.wait_for_answer(qid)
    if answer is None:
        return None
    await run.set_state(f"{name}:resumed", JobState.RUNNING)
    return {"status": "answered", "answer": answer.answer, "option_index": answer.option_index}


def _revise_from(applied: dict[str, Any]) -> str:
    """The outline the next proposal revises: the text the change request was about; nothing when a
    confirmation found no outline to confirm (an emptied file or the scaffold: a fresh proposal)."""
    return "" if applied.get("no_outline") else applied["markdown"]


async def _outline_phase(run: _WriteRun, evidence: dict[str, Any], mat: dict[str, Any]) -> dict[str, Any]:
    s, st, acc = run.s, run.acc.settings, run.acc
    state = await run.step("outline:state", _w_outline_state, s, st, evidence)
    if state["confirmed"]:
        return state["outline"]
    qid: str | None = state.get("question_id")
    previous = state["markdown"] if state["proposed"] or state.get("user_draft") else ""
    # the outline.md the next proposal replaces: a proposal never overwrites an edit saved meanwhile
    seen: str = state["markdown"]
    feedback = ""
    if qid is None and state["proposed"] and state.get("answered"):
        # answered after the last proposal, but the job stopped before it applied the answer (paused
        # at the next checkpoint, or the revisions of the last attempt were used up): apply it now
        applied = await run.step(
            "outline:pending", _w_apply_outline_answer, s, st, evidence, state["answered"]
        )
        acc.question_ids.append(state["answered"]["question_id"])
        if applied["confirmed"]:
            outline = applied["outline"]
            acc.outline_counts = Outline.model_validate(outline).counts()
            return outline
        feedback, previous, seen = applied["feedback"], _revise_from(applied), applied["markdown"]
    elif qid is None and state["proposed"]:
        # proposed earlier, but nobody waits any more (the job was paused or cancelled): ask again
        asked = await run.step(
            "outline:reask", _w_ask_outline, s, st, state["counts"], run.job_id, run.idem("outline", "reask")
        )
        qid = asked["id"]
    for rnd in range(MAX_OUTLINE_ROUNDS):
        tag = f"outline{rnd}"
        if qid is None:
            await run.control(f"{tag}:control")
            await run.progress(tag, "outlining", agents=[run.agent("outliner", "outlining")])
            res = await run.llm(
                f"{tag}:llm",
                "outliner",
                "outliner.outline",
                {
                    "paper": _paper_block(st),
                    "sections": _sections_block(st),
                    "materials": _materials_block(mat),
                    "evidence": _evidence_block(evidence),
                    "references": _references_block(evidence),
                    "figures": _figures_block(st),
                    "venue": fence(mat["venue"]),
                    "previous": fence(previous, limit=20_000),
                    "feedback": fence(feedback, limit=4_000),
                },
                OutlineDraft,
            )
            if res.get("error"):
                raise _StepFailed(f"the outline failed: {res['error']['code']}", details=res["error"])
            rec = await run.step(
                f"{tag}:record",
                _w_record_outline,
                s,
                st,
                evidence,
                res,
                bool(previous),
                run.job_id,
                run.idem(tag, "outline"),
                _sha(seen),
            )
            if rec.get("changed"):
                # the user saved their own outline.md during the outliner call: their text wins, and
                # the outliner starts again from it (a proposal never silently replaces an edit)
                previous = seen = rec["markdown"]
                continue
            acc.outline_rounds += 1
            acc.outline_counts = dict(rec["counts"])
            asked = await run.step(
                f"{tag}:ask", _w_ask_outline, s, st, rec["counts"], run.job_id, run.idem(tag, "ask")
            )
            qid = asked["id"]
        acc.question_ids.append(qid)
        answer = await _wait_outline(run, qid, f"{tag}:wait")
        if answer is None:
            raise _Blocked("outline_unanswered", acc.question_ids)
        applied = await run.step(f"{tag}:apply", _w_apply_outline_answer, s, st, evidence, answer)
        if applied["confirmed"]:
            outline = applied["outline"]
            acc.outline_counts = Outline.model_validate(outline).counts()
            return outline
        feedback, previous, seen, qid = applied["feedback"], _revise_from(applied), applied["markdown"], None
    raise _Blocked("outline_rounds_exhausted", acc.question_ids)


async def _sections_phase(
    run: _WriteRun, outline: dict[str, Any], evidence: dict[str, Any], mat: dict[str, Any]
) -> None:
    s, st, acc = run.s, run.acc.settings, run.acc
    headings = {n: h for n, h in st["sections"]}
    targets = [n for n in st["targets"] if n != "abstract"] + (
        ["abstract"] if "abstract" in st["targets"] else []
    )
    outline_text = _outline_summary(outline)
    common = {
        "paper": _paper_block(st),
        "outline": outline_text,
        "evidence": _evidence_block(evidence),
        "references": _references_block(evidence),
        "figures": _figures_block(st),
    }
    for k, name in enumerate(targets):
        if name in st["done"]:
            acc.done_count += 1
            continue
        tag = f"s{k}:{name}"
        heading = headings.get(name, name)
        await run.control(f"{tag}:control")
        await run.progress(
            tag, "drafting", agents=[run.agent("section_writer", "writing_section", section=heading)]
        )
        current = await run.step(f"{tag}:input", _w_section_input, s, st, name)
        if current.get("too_long"):
            log.warning("writing job %s: section %s is too long to rewrite; left as it is", run.job_id, name)
            acc.too_long_sections.append(name)
            continue
        res = await run.llm(
            f"{tag}:write",
            "section_writer",
            "section_writer.write",
            {
                **common,
                "section": name,
                "plan": _plan_block(outline, name, heading),
                "materials": _materials_block(mat),
                "venue": fence(mat["venue"]),
                "existing": fence(current["existing"], limit=EXISTING_LIMIT),
            },
            SectionDraft,
        )
        if res.get("error"):
            log.warning("writing job %s: section %s failed: %s", run.job_id, name, res["error"].get("code"))
            acc.failed_sections.append(name)
            continue
        draft = res["output"]
        body, meta = draft["body"], {"model": res.get("model"), "prompt_ref": res.get("prompt_ref"),
                                     "revision": current["revision"], "repaired": False,
                                     "author_raw": current["author_raw"],
                                     "author_defs": current.get("author_defs") or {},
                                     "sha256": current.get("sha256")}  # fmt: skip
        check = await run.step(
            f"{tag}:check",
            _w_check,
            s,
            st,
            name,
            body,
            current["author_raw"],
            current.get("author_defs") or {},
        )
        if check["issues"]:
            await run.progress(f"{tag}:repair", "drafting",
                               agents=[run.agent("section_writer", "repairing_section", section=heading)])  # fmt: skip
            rep = await run.llm(
                f"{tag}:repair",
                "section_writer",
                "section_writer.repair",
                {
                    "paper": common["paper"],
                    "section": name,
                    # the issues quote the model's own text (tokens): data like the draft
                    "issues": fence(issues_text(SectionIssue.model_validate(i) for i in check["issues"])),
                    "draft": fence(body, limit=60_000),
                    "evidence": common["evidence"],
                    "references": common["references"],
                    "figures": common["figures"],
                },
                SectionDraft,
            )
            if not rep.get("error") and rep.get("output"):
                body = rep["output"]["body"]
                # the draft's model stays on record: the repair keeps most of its text
                meta.update(
                    repaired=True, repair={"model": rep.get("model"), "prompt_ref": rep.get("prompt_ref")}
                )
                draft["needed_references"] = [
                    *draft.get("needed_references", []),
                    *rep["output"].get("needed_references", []),
                ]
        needs = []
        for need in draft.get("needed_references") or []:
            desc = " ".join(str(need.get("description") or "").split())[:200]
            if desc and desc.casefold() not in {n["description"].casefold() for n in needs}:
                needs.append({"description": desc, "reason": str(need.get("reason") or "")[:300]})
        meta["needed_references"] = needs  # recorded with the section: a resumed attempt still searches them
        saved = await run.step(
            f"{tag}:save", _w_save_section, s, st, name, body, meta, run.job_id, run.idem(tag, "save")
        )
        if saved.get("changed"):
            log.warning("writing job %s: section %s was edited meanwhile; the edit is kept", run.job_id, name)
            acc.changed_sections.append(name)
        else:
            acc.sections.append(saved)
        acc.done_count += 1


async def _references_phase(run: _WriteRun) -> None:
    s, st, acc = run.s, run.acc.settings, run.acc
    # from the events: also the requests of sections an earlier attempt of this job wrote
    acc.needed = await run.step("refs:needs", _w_needs, s, st["paper_id"], run.job_id)
    needed = acc.needed[:MAX_REFERENCE_SEARCHES]
    if not needed:
        return
    await run.control("refs:control")
    await run.progress(
        "refs", "references", agents=[run.agent("section_writer", "searching_references", count=len(needed))]
    )
    proposals = []
    for k, need in enumerate(needed):
        name = f"refs:{k}:lookup"
        usage = {
            "job_id": run.job_id,
            "point_id": None,
            "stage": "writing",
            "card": None,
            "idem": run.idem(name),
        }
        found = await run.step(name, _w_lookup_reference, s, need, usage)
        if found.get("error"):
            acc.lookups_failed += 1
        if found.get("candidates"):
            proposals.append({**need, "candidates": found["candidates"]})
    if proposals:
        acc.proposals = await run.step(
            "refs:propose", _w_propose, s, st, proposals, run.job_id, run.idem("refs", "propose")
        )


async def _build_phase(
    run: _WriteRun, evidence: dict[str, Any], tag: str = "", *, check_policy: bool = True
) -> None:
    """Build, then at most :data:`MAX_FIX_ROUNDS` compile-fix rounds. ``tag`` prefixes the step names
    and idempotency keys (the review job builds once per round)."""
    s, st, acc = run.s, run.acc.settings, run.acc
    section_files = {f"sections/{n}.tex" for n, _ in st["sections"]}
    prefix = st["dir"] + "/"
    for rnd in range(MAX_FIX_ROUNDS + 1):
        acc.fix_round = rnd
        await run.control(f"{tag}b{rnd}:control")
        await run.progress(
            f"{tag}b{rnd}", "building", agents=[run.agent("latex_fixer", "building", round=rnd + 1)]
        )
        build = await run.step(f"{tag}b{rnd}:build", _w_build, s, st, run.idem(f"{tag}b{rnd}", "build"))
        acc.builds.append(build)
        if build["ok"] or build.get("no_tex") or build.get("busy") or rnd == MAX_FIX_ROUNDS:
            return
        errors = build.get("errors") or []
        if any(e.get("code") in _RECORDER_CODES for e in errors):
            return  # a read or write outside build/: never handed to a model
        own = set(st.get("template_files") or ())
        if any(e.get("stage") == "compile" and str(e.get("file") or "").rpartition("/")[2] in own for e in errors):
            return  # the template itself is broken: no change of a section helps
        fixable = []
        for e in errors:
            rel = str(e.get("file") or "").removeprefix(prefix)
            if e.get("stage") == "compile" and rel in section_files:
                fixable.append({**e, "file": rel})
        files = sorted({e["file"] for e in fixable})[:4]
        if not files:
            return
        current = await run.step(f"{tag}b{rnd}:files", _w_fix_files, s, st, files, check_policy=check_policy)
        if not check_policy and (blocked := current.get("blocked")):
            acc.fixes.append({"round": rnd + 1, "changed": [], "rejected": [], "error": blocked})
            return
        await run.control(f"{tag}b{rnd}:fix:control")
        await run.progress(
            f"{tag}b{rnd}:fix", "fixing", agents=[run.agent("latex_fixer", "fixing", round=rnd + 1)]
        )
        errors_text = "\n".join(
            f"- {e['file']}:{e.get('line') or '?'}: {e.get('code')}"
            + (f" — {fence(e.get('message'), limit=300)}" if e.get("message") else "")
            for e in fixable[:20]
        )
        files_text = "\n\n".join(
            f"=== {rel} ===\n{fence(_numbered(current[rel]), limit=30_000)}"
            for rel in files
            if rel in current
        )
        res = await run.llm(
            f"{tag}b{rnd}:fix",
            "latex_fixer",
            "latex_fixer.fix",
            {
                "paper": _paper_block(st),
                "errors": errors_text,
                "files": files_text or "none",
                "evidence": _evidence_block(evidence),
                "references": _references_block(evidence),
            },
            LatexFix,
        )
        if res.get("error") or not (res.get("output") or {}).get("files"):
            acc.fixes.append(
                {
                    "round": rnd + 1,
                    "changed": [],
                    "rejected": [],
                    "error": (res.get("error") or {}).get("code"),
                }
            )
            return
        applied = await run.step(
            f"{tag}b{rnd}:apply",
            _w_apply_fix,
            s,
            st,
            res,
            files,
            current,
            run.job_id,
            run.idem(f"{tag}b{rnd}", "fix"),
            check_policy=check_policy,
        )
        acc.fixes.append({"round": rnd + 1, **applied})
        if not applied["changed"]:
            return


def _payload(run: _WriteRun, outcome: str, reason: str | None, finished: str) -> dict[str, Any]:
    acc = run.acc
    return {
        "outcome": outcome,
        "reason": reason,
        "started_at": acc.started_at,
        "finished_at": finished,
        "outline_rounds": acc.outline_rounds,
        "outline_counts": acc.outline_counts,
        "sections": acc.sections,
        "skipped": list(acc.settings.get("done") or []),
        "failed_sections": acc.failed_sections,
        "too_long_sections": acc.too_long_sections,
        "changed_sections": acc.changed_sections,
        "needed": len(acc.needed),
        "proposals": acc.proposals,
        "lookups_failed": acc.lookups_failed,
        "builds": acc.builds,
        "fixes": acc.fixes,
        "checks": acc.checks,
        "question_ids": acc.question_ids,
    }


async def _report(run: _WriteRun, outcome: str, reason: str | None) -> str:
    finished = (await run.ctx.now()).isoformat()
    return await run.step(
        f"write:report:{outcome}", _w_report, run.s, run.acc.settings, run.job_id,
        _payload(run, outcome, reason, finished), run.idem("report", outcome),
    )  # fmt: skip


def _result(run: _WriteRun, outcome: str, reason: str | None, report: str | None = None) -> WriteResult:
    acc = run.acc
    last = acc.builds[-1] if acc.builds else {}
    return WriteResult(
        job_id=run.job_id,
        outcome=outcome,
        reason=reason,
        paper_id=acc.settings.get("paper_id") or run.params.paper_id,
        sections_written=[x["section"] for x in acc.sections],
        build_ok=last.get("ok") if last else None,
        pdf=last.get("pdf") if last else None,
        report_path=report,
        summary={
            "attempt": run.attempt,
            "question_ids": list(dict.fromkeys(acc.question_ids)),
            "outline_rounds": acc.outline_rounds,
            "outline_counts": dict(acc.outline_counts),
            "neutralized": sum(int(x.get("neutralized") or 0) for x in acc.sections),
            "replaced": [x["section"] for x in acc.sections if x.get("replaced")],
            "changed_by_author": list(acc.changed_sections),
            "proposals": [p["id"] for p in acc.proposals],
            "builds": len(acc.builds),
            "no_tex": bool(last.get("no_tex")) if last else False,
            "failing_gates": [g.get("gate") for g in acc.checks.get("gates") or []],
        },
    )


async def _body(run: _WriteRun) -> WriteResult:
    s, acc = run.s, run.acc
    start = await run.start()
    if start.get("terminal"):
        return _result(
            run, start["terminal"] if start["terminal"] != "completed" else "done", "already_finished"
        )
    st = await run.step("write:settings", _w_settings, s, run.params, run.job_id)
    acc.settings = st
    acc.started_at = (await run.ctx.now()).isoformat()
    await run.progress("write", "starting", agents=[run.agent("orchestrator", "write_starting")])
    await run.control("write:control")
    if st["demo"]:
        await run.step("write:demo_library", _w_demo_library, s)
    evidence = await run.step("write:evidence", _w_evidence, s, st["paper_id"])
    mat = await run.step("write:materials", _w_materials, s, st)
    outline = await _outline_phase(run, evidence, mat)
    # the outline is confirmed: drafting may start (the library may have grown meanwhile)
    evidence = await run.step("write:evidence:drafting", _w_evidence, s, st["paper_id"])
    await _sections_phase(run, outline, evidence, mat)
    await _references_phase(run)
    await _build_phase(run, evidence)
    await run.control("checks:control")
    await run.progress("checks", "checking", agents=[run.agent("orchestrator", "checking")])
    acc.checks = await run.step("write:checks", _w_checks, s, st)
    await run.progress("write", "reporting", agents=[run.agent("orchestrator", "write_reporting")])
    path = await _report(run, "done", None)
    await run.progress("write", "done", verdict="done")
    await run.set_state("write:completed", JobState.COMPLETED)
    return _result(run, "done", None, path)


def report_stopped_write_job(s: ExploreServices, job_id: str, *, outcome: str = "cancelled") -> str | None:
    """Report and final ``job.progress`` (phase ``done``) of a writing job that was stopped outside
    its pipeline (the server cancels a job that waits for the outline answer by stopping its run, so
    the pipeline's own cancel handler never runs). Built from the events of the job: the sections it
    wrote, the references it proposed, its outline proposals. Not for workflows (reads the clock).
    Returns the report path, ``None`` when the paper is gone."""
    from orange_core.clock import utcnow
    from orange_core.papers import events as pevents

    job = s.jobs.get(job_id)
    params = dict(job.params or {})
    papers = _papers(s)
    try:
        paper = papers.get(str(params.get("paper_id") or ""))
        toml = papers.read_toml(paper.id, sync=False)
    except OrangeError:
        return None
    lang = toml.paper_language
    sections = [(n, section_title(n, lang)) for n in [*toml.sections, *toml.appendix]]
    settings = {
        "paper_id": paper.id,
        "dir": paper.dir,
        "locale": s.workspace.config.locale.agent_language,
        "sections": [list(x) for x in sections],
    }
    written: dict[str, dict[str, Any]] = {}
    proposals: list[dict[str, Any]] = []
    rounds = 0
    prefix = f"{job_id}:"
    for event in s.workspace.events.effective_events():
        if event.subject != paper.id:
            continue
        if event.type == pevents.PAPER_SECTION_WRITTEN and event.data.get("job_id") == job_id:
            name = str(event.data.get("section"))
            folder = papers.paper_dir(paper)
            try:  # a linked section file is not read
                todos = paper_files.read_text(folder, folder / f"sections/{name}.tex").count("\\todo{")
            except (OSError, UnicodeDecodeError, PaperFileLink):
                todos = 0
            written[name] = {"section": name, "todos": todos}
        elif event.type == pevents.PAPER_REFERENCES_PROPOSED and event.data.get("job_id") == job_id:
            proposals += [
                {
                    "id": p.get("id"),
                    "description": p.get("description"),
                    "candidates": len(p.get("candidates") or []),
                }
                for p in event.data.get("proposals") or []
                if isinstance(p, dict)
            ]
        elif event.type == pevents.PAPER_OUTLINE_PROPOSED and (event.idem or "").startswith(prefix):
            rounds += 1
    payload = {
        "outcome": outcome,
        "reason": "user",
        "finished_at": utcnow().isoformat(),
        "outline_rounds": rounds,
        "outline_counts": {},
        "sections": list(written.values()),
        "proposals": proposals,
    }
    rel = _w_report(s, settings, job_id, payload, f"{job_id}:stopped:report:{outcome}")
    progress = {**(job.progress or {}), "phase": "done", "agents": [], "verdict": "done"}
    _write_progress(s, job_id, progress, f"{job_id}:stopped:progress:{outcome}")
    return rel


async def write_pipeline(ctx: JobContext, services: ExploreServices, params: WriteParams) -> WriteResult:
    """The writing job of ``params.paper_id`` (see the module docstring)."""
    run = _WriteRun(ctx, services.for_task(params.models), params)
    try:
        return await _body(run)
    except _Blocked as blocked:
        # nothing waits any more (the outline question was withdrawn, or the revisions are used up):
        # the job pauses; resuming asks again
        await run.progress("write:blocked", "blocked", verdict="blocked")
        await run.set_state("write:blocked", JobState.PAUSED, f"blocked:{blocked.reason}")
        result = _result(run, "blocked", blocked.reason)
        result.summary["question_ids"] = list(dict.fromkeys(blocked.question_ids))
        return result
    except JobCancelled:
        if run.has_job:
            path = await _report(run, "cancelled", "user") if run.acc.settings else None
            await run.progress("write:cancelled", "done", verdict="done")
            await run.step("write:cancelled", _cancel_job, run.s, run.job_id, run.idem("cancelled"))
            return _result(run, "cancelled", "user", path)
        return _result(run, "cancelled", "user")
    except (JobPaused, BudgetExceeded) as exc:
        reason = "budget" if isinstance(exc, BudgetExceeded) else "user"
        await run.progress("write:paused", "paused", verdict="paused")
        await run.set_state("write:paused", JobState.PAUSED, reason)
        return _result(run, "paused", reason)
    except OrangeError as exc:
        log.warning("write job %s failed: %s (%s)", run.job_id, exc.code, exc.message)
        await run.set_state("write:failed", JobState.FAILED, exc.code, exc.message[:500])
        return _result(run, "failed", exc.code)
