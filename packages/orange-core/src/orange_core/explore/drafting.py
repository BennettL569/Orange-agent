"""The ``draft`` job (plan §5.2.1 "用户输入的研究点"): card drafts of the points a user adds, and bulk
imports of research ideas from notes or a PDF.

A point the user adds — often one sentence — starts as a **draft** (status ``draft``). This job:

1. *(import only)* reads the stored notes / PDF (visible text only), asks ``explorer.extract_points`` for
   the ideas it proposes, drops near duplicates of existing points and of each other
   (:func:`~orange_core.explore.pipelines.dedupe_cards`) and creates the rest as drafts;
2. for every draft: resolves the papers and PDFs the user gave (:mod:`orange_core.explore.references`;
   verified works become the card's closest works), then asks ``explorer.complete_card`` for the full
   card — title (only if the user gave none), problem, hypothesis, method, motivation, claimed delta,
   datasets, validation idea, search queries — and fills **only the empty fields**, while the point is still
   a draft. When the model needs a decision only the user can make, it asks in the inbox instead (stage
   ``draft.complete_card``); the answer starts a new draft job for the point. A small gap (wording,
   ordering, a cheap default parameter) the model fills with a basis the code can check is recorded as an
   assumption of the point (plan §5.6); without a valid basis it becomes that question.

The user then reviews, edits and confirms the card (``POST …/points/{id}/confirm``,
:func:`orange_core.points.drafting.confirm_draft`): ``draft`` → ``unverified``, queued at once with
``[points] verify_mode = "auto"``. A point confirmed while its draft job runs is left as the user
confirmed it (the job's results are dropped). Steps are keyed per point (``d<k>:<pid>:…``) and the
import's (``import:…``), so a resumed job continues where it stopped; an import that already created its
points does not extract again.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Sequence
from typing import Any

from orange_core.errors import BudgetExceeded, OrangeError
from orange_core.events import Actor
from orange_core.explore.contracts import DraftParams, DraftResult, ImportSource
from orange_core.explore.pipelines import (
    _ask_point_question,
    _complete_card_call,
    _finding,
    _guard,
    _literature_usage,
    _load_point,
    _point_references,
    _record_card_assumptions,
    _Run,
    common_settings,
    dedupe_cards,
    paper_bases,
    point_budget_exhausted,
)
from orange_core.explore.references import (
    REFERENCE_PDF_DIR,
    ImportRejected,
    PdfCache,
    SourceMissing,
    read_reference_pdf,
    stored_file,
)
from orange_core.explore.schemas import ExtractedPoints
from orange_core.jobs import JobState
from orange_core.kb.errors import KbIngestError
from orange_core.kb.ingest import read_pdf_best
from orange_core.points.model import DraftInfo, ImportOrigin, PointStatus, ReferencePdf
from orange_core.points.service import title_from_idea

__all__ = [
    "DRAFT_QUESTION_STAGE",
    "DRAFT_STAGE",
    "MAX_IMPORT_CHARS",
    "DraftFailed",
    "draft_pipeline",
]

log = logging.getLogger(__name__)

#: Budget stage of the draft job's LLM calls and literature lookups.
DRAFT_STAGE = "draft"
#: ``stage`` of the inbox questions the card draft asks (an answer starts a new draft job).
DRAFT_QUESTION_STAGE = "draft.complete_card"
#: Characters of an import source given to ``explorer.extract_points`` (the rest is left out).
MAX_IMPORT_CHARS = 60_000


class DraftFailed(OrangeError):
    """The ideas of an import source could not be extracted (the model call failed)."""

    code = "points.import_failed"
    http_status = 502


def _source_pdf(src: ImportSource) -> ReferencePdf | None:
    """The import source as the reference PDF it is attached as (a PDF stored under ``references/pdf/``)."""
    if src.media_type == "pdf" and src.base == "workspace" and src.path.startswith(f"{REFERENCE_PDF_DIR}/"):
        return ReferencePdf(name=src.name, path=src.path, sha256=src.sha256, size=src.size)
    return None


def _read_import_source(
    s: Any, source: dict[str, Any], pdf_cache: PdfCache | None = None
) -> dict[str, Any]:
    """Step body: the visible text of the stored import source, or ``{"error", "reason"}``. A PDF goes
    into the job's ``pdf_cache``: the drafts of the ideas found in it do not parse it again."""
    src = ImportSource.model_validate(source)
    base = s.workspace.root if src.base == "workspace" else s.workspace.paths.cache_dir
    try:
        path = stored_file(base, src.path, src.sha256)
    except SourceMissing:
        return {"error": SourceMissing.code, "reason": "missing_or_changed"}
    meta: dict[str, Any] = {}
    if src.media_type == "pdf":
        attached = _source_pdf(src)
        try:
            if attached is not None:
                pdf = read_reference_pdf(s.workspace.root, attached, s.app_config, pdf_cache)
            else:
                pdf = read_pdf_best(path, s.app_config)
        except SourceMissing:
            return {"error": SourceMissing.code, "reason": "missing_or_changed"}
        except KbIngestError as exc:
            return {
                "error": ImportRejected.code,
                "reason": str((exc.details or {}).get("reason") or "unreadable"),
            }
        text = "\n\n".join(pdf.pages)
        meta = {"pages": len(pdf.pages), "hidden_text_removed": pdf.hidden is not None}
    else:
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            return {"error": ImportRejected.code, "reason": "not_utf8"}
    text = text.strip()
    if not text:
        return {"error": ImportRejected.code, "reason": "empty"}
    return {"text": text[:MAX_IMPORT_CHARS], "truncated": len(text) > MAX_IMPORT_CHARS, **meta}


def _imported_by(s: Any, job_id: str) -> list[str]:
    """Step body: the points an earlier attempt of this import job already created (in source order)."""
    found: list[tuple[int, str]] = []
    for summary in s.points.list(include_archived=True, sort="created"):
        point = s.points.get(summary.id)
        origin = point.user_inputs.source if point.user_inputs else None
        if origin is not None and origin.job_id == job_id:
            found.append((origin.index, point.id))
    return [pid for _, pid in sorted(found)]


def _dedupe_import(s: Any, items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Step body: indexes of the extracted ideas to create, and the near duplicates left out
    (of an existing point, archived ones included, or of an earlier idea of the same source)."""
    existing = []
    for summary in s.points.list(include_archived=True, sort="created"):
        point = s.points.get(summary.id)
        existing.append(
            {"id": point.id, "title": point.title, "hypothesis": point.hypothesis or point.problem}
        )
    cards = [
        {
            "card": {"title": it.get("title", ""), "hypothesis": it.get("hypothesis") or it.get("idea", "")},
            "index": i,
        }
        for i, it in enumerate(items)
    ]
    kept, dropped = dedupe_cards(cards, existing)
    duplicates = []
    for entry in dropped:
        ref = str(entry["duplicate_of"])
        if ref.startswith("round:"):
            ref = f"file:{ref.removeprefix('round:')}"
        duplicates.append(
            {"title": entry["card"]["title"], "duplicate_of": ref, "similarity": entry["similarity"]}
        )
    return {"keep": [int(e["index"]) for e in kept], "duplicates": duplicates}


def _create_imported(
    s: Any, items: Sequence[dict[str, Any]], source: dict[str, Any], venue: str | None, job_id: str
) -> list[str]:
    """Step body: create the kept ideas as drafts (one transaction; idempotent per job and index). A PDF
    source is attached to each as a reference PDF."""
    src = ImportSource.model_validate(source)
    attached = _source_pdf(src)
    pdfs = [attached] if attached is not None else []
    created: list[str] = []
    with s.workspace.transaction():
        for item in items:
            index = int(item["index"])
            point = s.points.add_user_point(
                item["idea"],
                title=item.get("title") or None,
                hypothesis=item.get("hypothesis") or None,
                method=item.get("method") or None,
                datasets=item.get("datasets") or (),
                papers=item.get("papers") or (),
                pdfs=pdfs,
                venue=venue,
                draft=True,
                source=ImportOrigin(name=src.name, sha256=src.sha256, job_id=job_id, index=index),
                actor=Actor.agent("explorer"),
                idem=f"{job_id}:import:{index}",
            )
            created.append(point.id)
    return created


def _in_source(papers: Sequence[str], text: str) -> list[str]:
    """The paper ids of an extracted idea that the source really contains (a model may invent some)."""
    folded = " ".join(text.split()).casefold()
    return [p for p in papers if " ".join(p.split()).casefold() in folded]


def _draft_check(s: Any, pid: str, job_id: str, idem: str) -> dict[str, Any]:
    """Step body: whether ``pid`` is (still) a draft to complete — ``{"skip": outcome}`` when not.
    A draft this job takes on records the job (``DraftInfo(job_id, completed=False)``, an earlier
    error cleared), so the CLI and the web can follow it and stop offering "draft again"."""
    with s.workspace.transaction():
        if not s.points.exists(pid):
            return {"skip": "not_found"}
        point = s.points.get(pid)
        if point.status is not PointStatus.DRAFT:
            return {"skip": f"skipped:{point.status.value}"}
        if point.draft is not None and point.draft.job_id == job_id:
            if point.draft.completed:
                return {"skip": "drafted"}  # this job drafted it before it was paused / interrupted
        else:
            info = DraftInfo(job_id=job_id, completed=False, error=None)
            s.points.update_fields(
                pid, {"draft": info.model_dump(mode="json")}, actor=Actor.agent("explorer"), idem=idem
            )
            point = s.points.get(pid)
    return {"title": point.title}


def _mark_draft(s: Any, pid: str, job_id: str, error: str | None, idem: str) -> dict[str, Any]:
    """Step body: record that the draft of ``pid`` by ``job_id`` stopped (``error``: ``draft_failed``,
    ``budget``; ``None``: it waits for an answer) — only while it is still a draft."""
    with s.workspace.transaction():
        if not s.points.exists(pid):
            return {"marked": False}
        point = s.points.get(pid)
        if point.status is not PointStatus.DRAFT:
            return {"marked": False}
        info = DraftInfo(job_id=job_id, completed=False, error=error)
        s.points.update_fields(
            pid, {"draft": info.model_dump(mode="json")}, actor=Actor.agent("explorer"), idem=idem
        )
    return {"marked": True}


def _ask_draft_question(
    s: Any, pid: str, needs_input: dict[str, Any], job_id: str | None, idem: str
) -> dict[str, Any]:
    """Step body: ask the card draft's question in the inbox, only while ``pid`` is still a draft."""
    with s.workspace.transaction():
        if not s.points.exists(pid) or s.points.get(pid).status is not PointStatus.DRAFT:
            return {"question_id": None}
        return _ask_point_question(s, pid, needs_input, job_id, idem, stage=DRAFT_QUESTION_STAGE)


def _assume_in_draft(
    s: Any, pid: str, proposed: list[dict[str, Any]], bases: list[str], job_id: str | None, idem: str
) -> dict[str, Any]:
    """Step body: record the card draft's sourced assumptions (plan §5.6; a refused one becomes its
    question, stage ``draft.complete_card``), only while ``pid`` is still a draft (``{"skip": True}``
    otherwise)."""
    with s.workspace.transaction():
        if not s.points.exists(pid) or s.points.get(pid).status is not PointStatus.DRAFT:
            return {"skip": True}
        return _record_card_assumptions(s, pid, proposed, bases, job_id, idem, stage=DRAFT_QUESTION_STAGE)


def _fill_draft(s: Any, pid: str, out: dict[str, Any], job_id: str, idem: str) -> dict[str, Any]:
    """Step body: fill the **empty** fields of the draft ``pid`` from the model's card (the title only
    when the user gave none) and mark the draft completed — nothing when it is no longer a draft."""
    with s.workspace.transaction():
        if not s.points.exists(pid):
            return {"outcome": "not_found"}
        p = s.points.get(pid)
        if p.status is not PointStatus.DRAFT:
            return {"outcome": f"skipped:{p.status.value}"}
        patch: dict[str, Any] = {}
        user = p.user_inputs
        # the title only when the user typed none and nobody changed the one derived from the idea
        untouched = user is not None and not user.title and p.title == title_from_idea(user.idea)
        if untouched and str(out.get("title") or "").strip():
            title = title_from_idea(str(out["title"]))
            if title and title != p.title:
                patch["title"] = title
        for name in ("problem", "hypothesis", "method", "motivation", "claimed_delta"):
            value = str(out.get(name) or "").strip()
            if value and not str(getattr(p, name) or "").strip():
                patch[name] = value
        if not p.resources.datasets and out.get("datasets"):
            patch["resources"] = {**p.resources.model_dump(mode="json"), "datasets": list(out["datasets"])}
        if not p.validation.mve_plan and out.get("validation_idea"):
            patch["validation"] = {**p.validation.model_dump(mode="json"), "mve_plan": out["validation_idea"]}
        if out.get("search_queries"):
            prov = p.provenance.model_dump(mode="json")
            prov["search_queries"] = list(dict.fromkeys([*prov["search_queries"], *out["search_queries"]]))
            patch["provenance"] = prov
        filled = sorted(patch)
        patch["draft"] = DraftInfo(job_id=job_id, completed=True).model_dump(mode="json")
        s.points.update_fields(pid, patch, actor=Actor.agent("explorer"), idem=idem)
    return {"outcome": "drafted", "filled": filled}


async def _draft_point(run: _Run, pid: str, tag: str, pdf_cache: PdfCache | None = None) -> str:
    """Card draft of one point; returns its outcome (``drafted`` | ``needs_input`` | ``failed`` |
    ``budget`` | ``not_found`` | ``skipped:<status>``). The point's own budget running out stops only
    this point; a job or project budget pauses the job. ``pdf_cache``: the job's (a PDF shared by several
    points — an import's source — is parsed and identified once)."""
    s = run.s
    check = await run.step(f"{tag}:check", _draft_check, s, pid, run.job_id, run.idem(tag, "start"))
    if check.get("skip"):
        return str(check["skip"])
    try:
        name = f"{tag}:refs"
        usage = _literature_usage(run, name, DRAFT_STAGE, pid)
        refs = await run.step(name, _point_references, s, pid, usage, True, pdf_cache)
        snap = await run.step(f"{tag}:load", _load_point, s, pid)
        if snap is None:
            return "not_found"
        res = await _complete_card_call(run, pid, snap, tag, str(refs.get("papers") or "none"))
    except BudgetExceeded as exc:
        if not point_budget_exhausted(exc, pid):
            raise
        await run.step(f"{tag}:budget", _mark_draft, s, pid, run.job_id, "budget", run.idem(tag, "budget"))
        return "budget"
    if res.get("error"):
        await run.step(
            f"{tag}:failed", _mark_draft, s, pid, run.job_id, "draft_failed", run.idem(tag, "failed")
        )
        return "failed"
    if res.get("needs_input"):
        q = await run.step(
            f"{tag}:ask",
            _ask_draft_question,
            s,
            pid,
            res["needs_input"],
            run.job_id if run.has_job else None,
            run.idem(tag, "ask"),
        )
        if not q.get("question_id"):
            return "skipped:confirmed"
        run.acc.question_ids.append(q["question_id"])
        await run.step(f"{tag}:wait", _mark_draft, s, pid, run.job_id, None, run.idem(tag, "wait"))
        await run.findings(
            f"{tag}:ask:findings",
            None,
            [_finding("draft_needs_input", point_id=pid, pid=pid, question=q["question_id"])],
        )
        return "needs_input"
    proposed = list(res["output"].get("assumptions") or [])
    if proposed:
        # small gaps the model filled with a checked basis (plan §5.6): shown on the point and counted
        # in the inbox; a refused one is asked instead, and a blocking question makes the draft wait
        rec = await run.step(
            f"{tag}:assume",
            _assume_in_draft,
            s,
            pid,
            proposed,
            paper_bases(snap),
            run.job_id if run.has_job else None,
            run.idem(tag, "assume"),
        )
        if rec.get("skip"):
            return "skipped:confirmed"
        run.acc.question_ids.extend(q["question_id"] for q in rec["questions"])
        findings = [
            _finding("assumption", point_id=pid, pid=pid, assumption=aid) for aid in rec["assumptions"]
        ]
        findings += [
            _finding("draft_needs_input", point_id=pid, pid=pid, question=q["question_id"])
            for q in rec["questions"]
            if q["blocking"]
        ]
        if findings:
            await run.findings(f"{tag}:assume:findings", None, findings)
        if rec["blocking"]:
            await run.step(f"{tag}:wait", _mark_draft, s, pid, run.job_id, None, run.idem(tag, "wait"))
            return "needs_input"
    filled = await run.step(
        f"{tag}:fill", _fill_draft, s, pid, res["output"], run.job_id, run.idem(tag, "fill")
    )
    return str(filled["outcome"])


def _unescaped(item: dict[str, Any]) -> dict[str, Any]:
    """An extracted idea with the text it copied from the (HTML-escaped) source unescaped again."""
    out = dict(item)
    for key in ("title", "idea", "hypothesis", "method"):
        if isinstance(out.get(key), str):
            out[key] = html.unescape(out[key])
    for key in ("datasets", "papers"):
        if isinstance(out.get(key), list):
            out[key] = [html.unescape(x) if isinstance(x, str) else x for x in out[key]]
    return out


async def _import(
    run: _Run,
    params: DraftParams,
    duplicates: list[dict[str, Any]],
    info: dict[str, Any],
    pdf_cache: PdfCache | None = None,
) -> list[str]:
    """Extract, deduplicate and create the ideas of the import source; returns the new points' ids
    (``duplicates`` and ``info`` — ``truncated``, ``hidden_text_removed`` — are filled in). The source is
    untrusted data: it reaches the prompt HTML-escaped, so its text cannot close the ``<source>`` block."""
    s = run.s
    assert params.source is not None
    source = params.source.model_dump(mode="json")
    done = await run.step("import:done", _imported_by, s, run.job_id)
    if done:
        return list(done)
    await run.progress(
        "import", "importing", agents=[run.agent("explorer", "importing", source=params.source.name)]
    )
    await run.control("import:control")
    read = await run.step("import:read", _read_import_source, s, source, pdf_cache)
    if read.get("error") == SourceMissing.code:
        raise SourceMissing(
            f"{params.source.name} is missing or was changed", details={"path": params.source.path}
        )
    if read.get("error"):
        raise ImportRejected(
            f"{params.source.name} cannot be imported: {read.get('reason')}",
            details={"reason": read.get("reason"), "name": params.source.name},
        )
    direction = await run.step("import:direction", lambda: s.direction.read_text() or "none")
    res = await run.llm(
        "import:extract",
        run.spec(
            "import:extract",
            "explorer",
            "explorer.extract_points",
            {
                "direction": direction,
                "source_name": html.escape(params.source.name, quote=False),
                "text": html.escape(read["text"], quote=False),
                "max_points": params.max_points,
            },
            ExtractedPoints,
            DRAFT_STAGE,
        ),
    )
    if res.get("error"):
        err = res["error"] if isinstance(res["error"], dict) else {}
        raise DraftFailed(
            "the ideas of the import source could not be extracted",
            details={"reason": err.get("code"), "name": params.source.name},
        )
    items = [
        {**_unescaped(item), "index": i}
        for i, item in enumerate(res["output"].get("points") or [])
    ][: params.max_points]
    for item in items:
        item["papers"] = _in_source(item.get("papers") or [], read["text"])
    plan = await run.step("import:dedupe", _dedupe_import, s, items)
    duplicates.extend(plan["duplicates"])
    info["truncated"] = bool(read.get("truncated"))
    info["hidden_text_removed"] = bool(read.get("hidden_text_removed"))
    keep = [items[i] for i in plan["keep"]]
    if not keep:
        return []
    return list(await run.step("import:create", _create_imported, s, keep, source, params.venue, run.job_id))


async def draft_pipeline(ctx: Any, services: Any, params: DraftParams) -> DraftResult:
    """Card drafts of ``params.point_ids`` and — with ``params.source`` — of the ideas imported from it."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "draft")
    s = services
    outcomes: dict[str, str] = {}
    created: list[str] = []
    duplicates: list[dict[str, Any]] = []
    info: dict[str, Any] = {}
    # an import attaches its PDF to every idea it creates: parse and identify it once for the job
    pdf_cache = PdfCache()

    def report() -> dict[str, Any]:
        """What clients show of the job (in ``job.progress``: the job JSON has no result)."""
        return {"created": list(created), "duplicates": list(duplicates), "outcomes": dict(outcomes), **info}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> DraftResult:
        return DraftResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            outcomes=dict(outcomes),
            created=list(created),
            duplicates=list(duplicates),
            summary={"question_ids": list(dict.fromkeys([*run.acc.question_ids, *question_ids])), **info},
        )

    async def body() -> DraftResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        run.acc.settings = dict(await run.step("draft:settings", common_settings, s, None))
        run.max_rounds = 1
        ids = list(dict.fromkeys(params.point_ids))
        if params.source is not None:
            created.extend(await _import(run, params, duplicates, info, pdf_cache))
            ids += [pid for pid in created if pid not in ids]
            run.acc.added_count, run.acc.dropped_count = len(created), len(duplicates)
        if ids:
            await run.progress(
                "draft",
                "drafting_cards",
                agents=[run.agent("explorer", "drafting_cards", points=len(ids))],
                extra=report(),
            )
        for k, pid in enumerate(ids):
            await run.control(f"d{k}:control")
            outcomes[pid] = await _draft_point(run, pid, f"d{k}:{pid}", pdf_cache)
        await run.progress("draft", "done", verdict="done", extra=report())
        await run.set_state("draft:completed", JobState.COMPLETED)
        return make("done", None)

    return await _guard(run, body, make)
