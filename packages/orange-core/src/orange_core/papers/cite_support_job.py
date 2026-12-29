"""The citation support check job (``JobKind.CITE_SUPPORT``; ``docs/dev/WRITING.md`` part 5).

:func:`cite_support_pipeline` is a durable pipeline modelled on :mod:`orange_core.papers.reviewing`:
flow, retrieval, caching and quote verification are deterministic code; the model
(``citation_reviewer.support``) only judges one ``(citing sentence, cited work)`` pair at a time.

Steps:

1. ``cite:start`` and ``cite:settings`` — check paper status and link-safety, set job budget;
2. ``cite:plan`` — run :func:`~orange_core.papers.cite_support.plan_support`; only when at least one
   call is planned, check ``citation_reviewer`` price and family rule;
3. ``cite:<n>`` in batches of 4 with :func:`~orange_core.explore.pipelines._gather` — one
   :func:`check_one` step per distinct open key (cache check, source hash check, document-scoped KB
   retrieval with in-memory BM25 and abstract fallbacks, one ``_llm_step``, deterministic ``settle``,
   atomic cache write; step results never contain passages);
4. ``cite:record`` — write ``papers/<ID>/cite-support/report.json`` and ``report.md`` and commit
   ``paper.cite_support_checked``; then the job report via ``_write_report`` and ``report.generated``
   (kind ``cite_support``), final progress ``done`` and state ``COMPLETED``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from orange_core.budget.meter import request_metering
from orange_core.errors import BudgetExceeded, OrangeError
from orange_core.events import Actor, NewEvent
from orange_core.explore import events as xev
from orange_core.explore.pipelines import (
    LlmSpec,
    _cancel_job,
    _gather,
    _llm_step,
    _start_job,
    _write_progress,
)
from orange_core.explore.services import ExploreServices
from orange_core.i18n import t
from orange_core.jobs import JobCancelled, JobContext, JobPaused, JobState
from orange_core.kb.bm25 import BM25Index
from orange_core.kb.ingest import LoadedSource, chunk_source
from orange_core.kb.model import KbLayer, MediaType
from orange_core.kb.retriever import SearchFilters
from orange_core.literature.library import Library
from orange_core.papers import cite_support as cs
from orange_core.papers import events as pevents
from orange_core.papers import review as rv
from orange_core.papers.cite_support_schemas import (
    VERDICTS,
    CiteSupportParams,
    CiteSupportResult,
    SupportDraft,
    SupportItem,
)
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.reviewing import _family_rule, author_tokens
from orange_core.papers.writing import _Acc, _papers, _sha, _write_report, _WriteRun
from orange_core.prompts import fence

__all__ = [
    "BATCH_SIZE",
    "CITE_SUPPORT_ACTIVITY_KEYS",
    "CITE_SUPPORT_PHASES",
    "check_one",
    "cite_support_pipeline",
    "render_job_report",
    "report_stopped_cite_support_job",
]

log = logging.getLogger(__name__)

BATCH_SIZE = 4
#: Stable ``job.progress`` phases of ``cite_support`` (message ``explore.phase.<phase>``).
CITE_SUPPORT_PHASES: tuple[str, ...] = ("starting", "checking_support", "reporting", "paused", "done")
#: ``agents[].activity_key`` values of ``cite_support`` (message ``explore.activity.<key>``).
CITE_SUPPORT_ACTIVITY_KEYS: tuple[str, ...] = (
    "cite_support_starting",
    "checking_cite_support",
    "cite_support_reporting",
)


class _CallsFailed(Exception):
    """Internal: at least 4 model calls failed and none succeeded."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ============================================================================================
# step functions (run inside ctx.step)
# ============================================================================================


def _cs_settings(s: ExploreServices, params: CiteSupportParams, job_id: str) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(params.paper_id)
    papers.read_toml(paper.id, actor=Actor.system("cite_support"))
    toml = papers.check_cite_support(paper.id)
    if params.budget is not None:
        status = s.budget.status("job", job_id)
        if status.limit_source != "set":
            s.budget.set_limit(
                "job",
                job_id,
                float(params.budget),
                s.workspace.config.budget.currency,
                actor=Actor.user(),
                idem=f"{job_id}:budget",
            )
    prompt_ref = s.prompts.get(cs.PROMPT_ID).ref
    return {
        "paper_id": paper.id,
        "dir": paper.dir,
        "title": toml.title,
        "locale": s.workspace.config.locale.agent_language,
        "prompt_ref": prompt_ref,
        "refresh": bool(params.refresh),
    }


def _cs_plan(s: ExploreServices, st: dict[str, Any], job_id: str) -> dict[str, Any]:
    papers = _papers(s)
    plan = cs.plan_support(
        papers,
        st["paper_id"],
        st["prompt_ref"],
        refresh=bool(st.get("refresh")),
        job_id=job_id,
    )
    avoid_families: list[str] = []
    if int(plan.estimate.get("calls") or 0) > 0:
        s.require_priced_role("citation_reviewer")
        rule = _family_rule(s, st["paper_id"], roles=("citation_reviewer",))
        avoid_families = list(rule.get("citation_reviewer") or [])
    return {
        "items": [i.model_dump(mode="json") for i in plan.items],
        "open_keys": list(plan.open_keys),
        "open_specs": dict(plan.open_specs),
        "prior_call_keys": list(plan.prior_call_keys),
        "skipped": plan.skipped,
        "estimate": dict(plan.estimate),
        "avoid_families": avoid_families,
    }


def _step_result(
    key: str,
    *,
    verdict: str,
    basis: str | None = None,
    quote: str = "",
    explanation: str = "",
    reason: str | None = None,
    weak_reason: str | None = None,
    proposed_verdict: str | None = None,
    model: str | None = None,
    cached: bool = False,
    called: bool = False,
    error_code: str | None = None,
) -> dict[str, Any]:
    """JSON-safe result of :func:`check_one` (never includes passage texts)."""
    return {
        "key": key,
        "verdict": verdict,
        "basis": basis,
        "quote": quote,
        "explanation": explanation,
        "reason": reason,
        "weak_reason": weak_reason,
        "proposed_verdict": proposed_verdict,
        "model": model,
        "cached": cached,
        "called": called,
        "error_code": error_code,
    }


def _cache_put_safe(
    s: ExploreServices, key: str, entry: dict[str, Any], *, job_id: str | None = None
) -> None:
    try:
        cs.cache_put(s.workspace, key, entry, job_id=job_id)
    except (OSError, PaperFileLink) as exc:
        log.warning("cite-support cache write failed for %s: %s", key[:12], exc)


async def check_one(s: ExploreServices, spec: dict[str, Any]) -> dict[str, Any]:
    """Check one distinct open ``(sentence, citekey)`` key (also called by the cite-support eval).

    Checks the local cache first (honouring ``refresh`` via :func:`~orange_core.papers.cite_support.usable`),
    verifies the redacted source SHA-256 has not changed, retrieves passages strictly from the hashed
    text (KB if up to date -> in-memory ``chunk_source`` + ``BM25Index`` -> abstract), runs one
    ``_llm_step`` for ``citation_reviewer.support``, settles the quote deterministically and caches
    the result. Never returns passages.
    """
    key = str(spec["key"])
    job_id = spec.get("job_id")
    refresh = bool(spec.get("refresh", False))
    cached = cs.cache_get(s.workspace, key)
    if cs.usable(cached, refresh, job_id):
        assert cached is not None
        own_call = bool(job_id) and cached.get("job_id") == job_id and bool(cached.get("model"))
        return _step_result(
            key,
            verdict=str(cached["verdict"]),
            basis=cached.get("basis"),
            quote=str(cached.get("quote") or ""),
            explanation=str(cached.get("explanation") or ""),
            reason=cached.get("reason"),
            weak_reason=cached.get("weak_reason"),
            proposed_verdict=cached.get("proposed_verdict"),
            model=cached.get("model"),
            cached=not own_call,
            called=own_call,
        )

    tokens: list[str] = []
    if spec.get("paper_id"):
        tokens = author_tokens(_papers(s).read_toml(str(spec["paper_id"]), sync=False))

    citekey = str(spec["citekey"])
    entry = Library.for_workspace(s.workspace).get(citekey)
    if entry is None:
        return _step_result(key, verdict="cannot_check", reason="source_changed")
    source = cs.load_source(s.workspace, entry)
    if cs.sent_sha(source, tokens) != spec.get("source_sha"):
        return _step_result(key, verdict="cannot_check", reason="source_changed")

    sentence = str(spec["sentence"])
    query = cs.query_text(sentence, citekey=citekey)
    sent_passages: list[tuple[str, str]] = []
    passages_block = ""
    basis: Literal["fulltext", "abstract"] | None = None
    by_vector = False

    if source.body and query:
        raw_passages: list[str] = []
        kb_scoped: list[Any] = []
        # 1. Knowledge base restricted to this cited work's single document (kept only if up to date)
        if s.kb is not None and source.relpath:
            doc_id = f"references:{source.relpath}"
            attribution = s.attribution("embedder", stage="cite_support", job_id=job_id)
            with request_metering(attribution, idem=spec.get("idem")):
                try:
                    hits = await s.kb.search(
                        query,
                        k=cs.TOP_K,
                        filters=SearchFilters(layers=[KbLayer.REFERENCES], doc_ids=[doc_id]),
                    )
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    log.warning("cite-support KB search failed for %s: %s", citekey, exc)
                    hits = []
            scoped = [h for h in hits if h.doc_id == doc_id and h.text.strip()]
            if scoped:
                body_compact = "".join(source.body.split())
                if all("".join(h.text.split()) in body_compact for h in scoped):
                    raw_passages = [h.text for h in scoped]
                    kb_scoped = scoped

        # 2. Fallback: in-memory chunk_source + BM25Index on the hashed source.body (never re-opens file)
        if not raw_passages:
            try:
                drafts = chunk_source(
                    LoadedSource(
                        media_type=MediaType.MARKDOWN,
                        text=source.body,
                        title=entry.title or citekey,
                    )
                )
                if drafts:
                    docs = [
                        (
                            str(i),
                            (" > ".join(d.heading_path) + "\n" + d.text) if d.heading_path else d.text,
                        )
                        for i, d in enumerate(drafts)
                    ]
                    bm25 = BM25Index(docs)
                    scored = bm25.search(query, cs.TOP_K)
                    raw_passages = [
                        drafts[int(cid)].text for cid, _score in scored if drafts[int(cid)].text.strip()
                    ]
            except Exception as exc:
                log.warning("cite-support in-memory BM25 failed for %s: %s", citekey, exc)

        if raw_passages:
            sent_passages, passages_block, kept_indices = cs._pack_passages(
                raw_passages, tokens=tokens, limit=cs.MAX_PASSAGE_CHARS
            )
            if sent_passages:
                basis = "fulltext"
                by_vector = bool(kb_scoped) and any(
                    "vector" in (kb_scoped[i].matched_by or ()) for i in kept_indices
                )

    # 3. Fallback: abstract as single passage (also when all full-text passages were redacted away)
    if not sent_passages and source.abstract:
        sent_passages, passages_block, _kept = cs._pack_passages(
            [source.abstract], tokens=tokens, limit=cs.MAX_PASSAGE_CHARS
        )
        if sent_passages:
            basis = "abstract"
            by_vector = False

    if not sent_passages or basis is None:
        settled_empty = {
            "verdict": "cannot_check",
            "basis": None,
            "quote": "",
            "explanation": "",
            "reason": "no_passage",
            "weak_reason": None,
            "proposed_verdict": None,
            "model": None,
        }
        _cache_put_safe(s, key, settled_empty, job_id=job_id)
        return _step_result(key, **settled_empty, cached=False, called=False)

    work_line = (
        cs.format_work_line(entry, tokens)
        if tokens
        else str(spec.get("work") or cs.format_work_line(entry, tokens))
    )
    avoid = tuple(spec.get("avoid_families") or ())
    llm_spec = LlmSpec(
        role="citation_reviewer",
        prompt_id=cs.PROMPT_ID,
        vars={
            "work": work_line,
            "basis": basis,
            "sentence": fence(sentence, limit=cs.MAX_SENTENCE_CHARS),
            "context": fence(str(spec.get("context") or ""), limit=4000),
            "passages": passages_block,
        },
        output_type=SupportDraft,
        stage="cite_support",
        idem=str(spec["idem"]),
        job_id=job_id,
        language=str(spec.get("locale") or "en"),
        avoid_families=avoid or None,
    )
    res = await _llm_step(s, llm_spec)
    if res.get("error") or not res.get("output"):
        err_code = str((res.get("error") or {}).get("code") or "runtime.error")
        return _step_result(
            key,
            verdict="cannot_check",
            basis=basis,
            reason="model_error",
            model=res.get("model"),
            cached=False,
            called=True,
            error_code=err_code,
        )

    src_for_lang = source.body if basis == "fulltext" else (source.abstract or "")
    cross_lang = cs.is_cross_language(sentence, src_for_lang or "")
    settled = cs.settle(
        res["output"],
        sent_passages,
        source,
        basis=basis,
        cross_language=cross_lang,
        by_vector=by_vector,
    )
    settled["model"] = res.get("model")
    _cache_put_safe(s, key, settled, job_id=job_id)
    return _step_result(key, **settled, cached=False, called=True)


def _cs_record(
    s: ExploreServices,
    st: dict[str, Any],
    job_id: str,
    plan: dict[str, Any],
    results_by_key: dict[str, dict[str, Any]],
    calls_made: int,
    created_at: str,
    idem: str,
) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(st["paper_id"])
    merged: list[SupportItem] = []
    for raw in plan.get("items") or []:
        item = SupportItem.model_validate(raw)
        if item.key and item.key in results_by_key:
            res = results_by_key[item.key]
            item = item.model_copy(
                update={
                    "verdict": res["verdict"],
                    "basis": res.get("basis"),
                    "quote": str(res.get("quote") or ""),
                    "explanation": str(res.get("explanation") or ""),
                    "reason": res.get("reason"),
                    "weak_reason": res.get("weak_reason"),
                    "proposed_verdict": res.get("proposed_verdict"),
                    "model": res.get("model"),
                    "cached": bool(res.get("cached", False)),
                }
            )
        merged.append(item)

    report = cs.build_report(
        paper.id,
        merged,
        job_id=job_id,
        created_at=created_at,
        prompt_ref=st.get("prompt_ref"),
        skipped=int(plan.get("skipped") or 0),
        calls=calls_made,
    )
    written = cs.write_report_files(papers, paper, report, str(st.get("locale") or "en"))
    event_data = {
        "job_id": job_id,
        "path": written["path"],
        "sha256": written["sha256"],
        "pairs": report.pairs,
        "supported": int(report.counts.get("supported", 0)),
        "partly_supported": int(report.counts.get("partly_supported", 0)),
        "contradicted": int(report.counts.get("contradicted", 0)),
        "not_found": int(report.counts.get("not_found", 0)),
        "cannot_check": int(report.counts.get("cannot_check", 0)),
        "weak": report.weak,
        "lowered": report.lowered,
        "calls": report.calls,
        "cached": report.cached,
        "skipped": report.skipped,
    }
    with s.workspace.transaction():
        if not papers._replayed(idem):
            s.workspace.commit(
                NewEvent(
                    type=pevents.PAPER_CITE_SUPPORT_CHECKED,
                    actor=Actor.agent("citation_reviewer"),
                    subject=paper.id,
                    data=event_data,
                    idem=idem,
                )
            )
    return {**event_data, "counts": report.counts, "md_path": written["md_path"]}


def render_job_report(settings: dict[str, Any], job_id: str, payload: dict[str, Any]) -> str:
    """Short Markdown job report (``papers/<ID>/reports/<job>.md``) in the agent language."""
    locale = str(settings.get("locale") or "en")

    def r(key: str, **args: Any) -> str:
        return t(f"papers.cite_support.job_report.{key}", locale, **args)

    paper_id = settings.get("paper_id") or "-"
    lines: list[str] = [f"# {r('title', paper=paper_id, job=job_id)}", ""]
    lines += [f"> {t('papers.cite_support.md.notice', locale)}", ""]
    if settings.get("title"):
        lines += [f"**{rv.md_text(settings['title'])}**", ""]
    outcome = str(payload.get("outcome") or "done")
    reason = payload.get("reason")
    lines.append(r("outcome", outcome=t(f"papers.cite_support.outcome.{outcome}", locale)))
    if reason:
        lines.append(r("reason", reason=t(f"papers.cite_support.stop.{reason}", locale)))
    lines.append("")
    if payload.get("pairs") is not None:
        lines.append(
            t(
                "papers.cite_support.md.summary",
                locale,
                pairs=int(payload.get("pairs") or 0),
                contradicted=int(payload.get("contradicted") or 0),
                not_found=int(payload.get("not_found") or 0),
                partly_supported=int(payload.get("partly_supported") or 0),
                cannot_check=int(payload.get("cannot_check") or 0),
                supported=int(payload.get("supported") or 0),
            )
        )
        lines.append(
            r(
                "stats",
                calls=int(payload.get("calls") or 0),
                cached=int(payload.get("cached") or 0),
                weak=int(payload.get("weak") or 0),
                lowered=int(payload.get("lowered") or 0),
                skipped=int(payload.get("skipped") or 0),
            )
        )
        if payload.get("path"):
            lines.append(r("files", path=str(payload["path"])))
    elif payload.get("pairs_total") is not None:
        lines.append(
            r(
                "partial",
                done=int(payload.get("pairs_done") or 0),
                total=int(payload.get("pairs_total") or 0),
            )
        )
    return "\n".join(lines).rstrip() + "\n"


def _cs_job_report(
    s: ExploreServices, st: dict[str, Any], job_id: str, payload: dict[str, Any], idem: str
) -> str:
    text = render_job_report(st, job_id, payload)
    rel = _write_report(s, st, job_id, text)
    s.workspace.commit(
        NewEvent(
            type=xev.REPORT_GENERATED,
            actor=Actor.agent("reporter"),
            subject=job_id,
            data={
                "path": rel,
                "sha256": _sha(text),
                "job_id": job_id,
                "points": 0,
                "kind": "cite_support",
                "paper_id": st["paper_id"],
            },
            idem=idem,
        )
    )
    return rel


# ============================================================================================
# run context and pipeline
# ============================================================================================


@dataclass
class _CSAcc(_Acc):
    pairs_total: int = 0
    pairs_done: int = 0
    calls_made: int = 0
    recorded: dict[str, Any] = field(default_factory=dict)
    partial_counts: dict[str, int] = field(default_factory=lambda: {v: 0 for v in VERDICTS})


class _SupportRun(_WriteRun):
    def __init__(self, ctx: JobContext, s: ExploreServices, params: CiteSupportParams) -> None:
        self.ctx = ctx
        self.s = s
        self.params = params  # type: ignore[assignment]
        self.job_id = params.job_id
        self.attempt = 0
        self.has_job = False
        self.acc = _CSAcc()

    async def start(self) -> dict[str, Any]:
        info = await self.step("cite:start", _start_job, self.s, self.job_id)
        self.attempt = int(info["attempt"])
        self.has_job = bool(info["has_job"])
        return info

    async def progress(
        self, name: str, phase: str, *, agents: Any = (), verdict: str = "continue"
    ) -> None:
        if not self.has_job:
            return
        acc: _CSAcc = self.acc  # type: ignore[assignment]
        data = {
            "round": 0,
            "max_rounds": 0,
            "phase": phase,
            "agents": list(agents),
            "paper_id": acc.settings.get("paper_id") or self.params.paper_id,
            "pairs_total": acc.pairs_total,
            "pairs_done": acc.pairs_done,
            "verdict": verdict,
        }
        await self.step(
            f"{name}:progress:{phase}",
            _write_progress,
            self.s,
            self.job_id,
            data,
            self.idem(name, "progress", phase),
        )


def _result(
    run: _SupportRun, outcome: str, reason: str | None, report: str | None = None
) -> CiteSupportResult:
    acc: _CSAcc = run.acc  # type: ignore[assignment]
    rec = acc.recorded
    return CiteSupportResult(
        job_id=run.job_id,
        outcome=outcome,
        reason=reason,
        paper_id=acc.settings.get("paper_id") or run.params.paper_id,
        report_path=report,
        summary={
            "attempt": run.attempt,
            "pairs": int(rec.get("pairs", acc.pairs_total)),
            "pairs_done": acc.pairs_done,
            "calls": int(rec.get("calls", acc.calls_made)),
            "cached": int(rec.get("cached", 0)),
            "weak": int(rec.get("weak", 0)),
            "lowered": int(rec.get("lowered", 0)),
            "skipped": int(rec.get("skipped", 0)),
            "counts": dict(rec.get("counts") or acc.partial_counts),
        },
    )


async def _job_report(
    run: _SupportRun, outcome: str, reason: str | None, payload_extra: dict[str, Any]
) -> str:
    finished = (await run.ctx.now()).isoformat()
    payload = {
        "outcome": outcome,
        "reason": reason,
        "started_at": run.acc.started_at,
        "finished_at": finished,
        **payload_extra,
    }
    return await run.step(
        f"cite:report:{outcome}",
        _cs_job_report,
        run.s,
        run.acc.settings,
        run.job_id,
        payload,
        run.idem("report", outcome),
    )


async def _body(run: _SupportRun) -> CiteSupportResult:
    s = run.s
    acc: _CSAcc = run.acc  # type: ignore[assignment]
    start = await run.start()
    if start.get("terminal"):
        return _result(
            run,
            start["terminal"] if start["terminal"] != "completed" else "done",
            "already_finished",
        )
    st = await run.step("cite:settings", _cs_settings, s, run.params, run.job_id)
    acc.settings = st
    acc.started_at = (await run.ctx.now()).isoformat()
    await run.progress("cite", "starting", agents=[run.agent("citation_reviewer", "cite_support_starting")])
    await run.control("cite:control")

    plan = await run.step("cite:plan", _cs_plan, s, st, run.job_id)
    open_keys = list(plan.get("open_keys") or [])
    open_specs = dict(plan.get("open_specs") or {})
    open_set = set(open_keys)
    plan_items = list(plan.get("items") or [])
    acc.pairs_total = len(plan_items)
    key_pair_counts: dict[str, int] = {}
    for item in plan_items:
        k = item.get("key")
        if k in open_set:
            key_pair_counts[k] = key_pair_counts.get(k, 0) + 1
        else:
            acc.pairs_done += 1
            v = str(item.get("verdict") or "cannot_check")
            if v in acc.partial_counts:
                acc.partial_counts[v] += 1

    results_by_key: dict[str, dict[str, Any]] = {}
    called_keys: set[str] = set(plan.get("prior_call_keys") or [])
    acc.calls_made = len(called_keys)
    calls_ok = len(called_keys)
    answered_from_cache = sum(1 for item in plan_items if item.get("cached"))
    calls_failed = 0
    last_error_code: str | None = None

    for batch_idx, offset in enumerate(range(0, len(open_keys), BATCH_SIZE)):
        batch = open_keys[offset : offset + BATCH_SIZE]
        await run.control(f"cite:b{batch_idx}:control")
        step_aws = []
        for j, key in enumerate(batch):
            n = offset + j
            spec = {
                **open_specs[key],
                "paper_id": st["paper_id"],
                "job_id": run.job_id,
                "idem": run.idem("cite", n),
                "locale": st["locale"],
                "refresh": st["refresh"],
                "avoid_families": plan.get("avoid_families") or [],
            }
            step_aws.append(run.step(f"cite:{n}", check_one, s, spec))
        batch_results = await _gather(step_aws)
        for key, res in zip(batch, batch_results, strict=True):
            results_by_key[key] = res
            pair_n = key_pair_counts.get(key, 1)
            acc.pairs_done += pair_n
            v = str(res.get("verdict") or "cannot_check")
            if v in acc.partial_counts:
                acc.partial_counts[v] += pair_n
            if res.get("called"):
                called_keys.add(key)
                acc.calls_made = len(called_keys)
                if res.get("reason") == "model_error":
                    calls_failed += 1
                    last_error_code = str(res.get("error_code") or "runtime.error")
                else:
                    calls_ok += 1
            elif res.get("cached"):
                answered_from_cache += pair_n
        await run.progress(
            f"cite:b{batch_idx}",
            "checking_support",
            agents=[
                run.agent(
                    "citation_reviewer",
                    "checking_cite_support",
                    done=acc.pairs_done,
                    total=acc.pairs_total,
                )
            ],
        )
        if calls_failed >= 4 and calls_ok == 0:
            raise _CallsFailed(
                last_error_code or "runtime.error",
                f"{calls_failed} citation support calls failed and none succeeded",
            )

    if calls_failed > 0 and calls_ok == 0 and answered_from_cache == 0:
        raise _CallsFailed(
            last_error_code or "runtime.error",
            f"{calls_failed} citation support call(s) failed and none succeeded",
        )

    await run.control("cite:record:control")
    created = (await run.ctx.now()).isoformat()
    recorded = await run.step(
        "cite:record",
        _cs_record,
        s,
        st,
        run.job_id,
        plan,
        results_by_key,
        acc.calls_made,
        created,
        run.idem("record"),
    )
    acc.recorded = recorded
    reason = "no_citations" if int(recorded.get("pairs") or 0) == 0 else None
    await run.progress(
        "cite", "reporting", agents=[run.agent("orchestrator", "cite_support_reporting")]
    )
    report_path = await _job_report(run, "done", reason, recorded)
    await run.progress("cite", "done", verdict="done")
    await run.set_state("cite:completed", JobState.COMPLETED, reason)
    return _result(run, "done", reason, report_path)


def report_stopped_cite_support_job(
    s: ExploreServices, job_id: str, *, outcome: str = "cancelled"
) -> str | None:
    """Report and final ``job.progress`` for a ``cite_support`` job stopped outside its pipeline
    (e.g. a paused job cancelled by the server). Not for workflows (reads the clock)."""
    from orange_core.clock import utcnow

    job = s.jobs.get(job_id)
    params = dict(job.params or {})
    papers = _papers(s)
    try:
        paper = papers.get(str(params.get("paper_id") or ""))
        toml = papers.read_toml(paper.id, sync=False)
    except OrangeError:
        return None
    st = {
        "paper_id": paper.id,
        "dir": paper.dir,
        "title": toml.title,
        "locale": s.workspace.config.locale.agent_language,
    }
    prog = dict(job.progress or {})
    payload = {
        "outcome": outcome,
        "reason": "user",
        "finished_at": utcnow().isoformat(),
        "pairs_done": int(prog.get("pairs_done") or 0),
        "pairs_total": int(prog.get("pairs_total") or 0),
    }
    rel = _cs_job_report(s, st, job_id, payload, f"{job_id}:stopped:report:{outcome}")
    progress = {**prog, "phase": "done", "agents": [], "verdict": "done"}
    _write_progress(s, job_id, progress, f"{job_id}:stopped:progress:{outcome}")
    return rel


async def cite_support_pipeline(
    ctx: JobContext, services: ExploreServices, params: CiteSupportParams
) -> CiteSupportResult:
    """Durable citation support check pipeline of ``params.paper_id``."""
    run = _SupportRun(ctx, services.for_task(params.models), params)
    try:
        return await _body(run)
    except JobCancelled:
        if run.has_job:
            acc: _CSAcc = run.acc  # type: ignore[assignment]
            extra = {
                "pairs_done": acc.pairs_done,
                "pairs_total": acc.pairs_total,
                "calls": acc.calls_made,
                **acc.partial_counts,
            }
            path = await _job_report(run, "cancelled", "user", extra) if acc.settings else None
            await run.progress("cite:cancelled", "done", verdict="done")
            await run.step("cite:cancelled", _cancel_job, run.s, run.job_id, run.idem("cancelled"))
            return _result(run, "cancelled", "user", path)
        return _result(run, "cancelled", "user")
    except (JobPaused, BudgetExceeded) as exc:
        reason = "budget" if isinstance(exc, BudgetExceeded) else "user"
        await run.progress("cite:paused", "paused", verdict="paused")
        await run.set_state("cite:paused", JobState.PAUSED, reason)
        return _result(run, "paused", reason)
    except _CallsFailed as exc:
        log.warning("cite_support job %s failed: %s (%s)", run.job_id, exc.code, exc.message)
        await run.set_state("cite:failed", JobState.FAILED, exc.code, exc.message[:500])
        return _result(run, "failed", exc.code)
    except OrangeError as exc:
        log.warning("cite_support job %s failed: %s (%s)", run.job_id, exc.code, exc.message)
        await run.set_state("cite:failed", JobState.FAILED, exc.code, exc.message[:500])
        return _result(run, "failed", exc.code)
