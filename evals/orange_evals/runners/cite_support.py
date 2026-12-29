"""cite-support (baseline only; constructed pairs): runs each item in a scratch workspace through
the exact same :func:`orange_core.papers.cite_support_job.check_one` as the durable job.

All items are constructed (``constructed: true``) and say nothing about quality on real papers.
Baseline only — no gate (:data:`orange_evals.gates.BASELINE_ONLY_SETS`). Skipped by ``all`` under
``--runtime real`` unless named explicitly.
"""

from __future__ import annotations

from typing import Any

from orange_evals.datasets import CiteSupportItem, Dataset
from orange_evals.metrics import cite_support_metrics
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import new_workspace, services_for

SET = "cite-support"
ROLES = ["citation_reviewer"]
_CITEKEY = "source_item"


async def _eval_one(ctx: RunContext, item: CiteSupportItem, usage: LedgerUsage) -> dict[str, Any]:
    from orange_core.literature.library import Library
    from orange_core.literature.model import Work, WorkIds
    from orange_core.literature.service import VerificationMethod, VerificationResult
    from orange_core.papers import cite_support as cs
    from orange_core.papers.cite_support_job import check_one
    from orange_core.references.fulltext import parsed_document

    env = ctx.env()
    ws = new_workspace(ctx.scratch / SET / item.id, locale=item.lang)
    s = None
    try:
        s = services_for(ws, env)
        lib = Library.for_workspace(ws)
        work = Work(
            ids=WorkIds(dblp=f"eval/{item.id}"),
            title="Constructed source",
            authors=[],
            year=None,
            abstract=item.abstract,
        )
        ver = VerificationResult(exists=True, verified=True, method=VerificationMethod.DBLP, work=work)
        entry = lib.add(work, citekey=_CITEKEY, verification=ver)
        if item.fulltext is not None:
            parsed_dir = ws.paths.references_parsed
            parsed_dir.mkdir(parents=True, exist_ok=True)
            rel = f"references/parsed/{_CITEKEY}.md"
            (ws.root / rel).write_text(parsed_document({"citekey": _CITEKEY}, item.fulltext), encoding="utf-8")
            entry = lib.set_fulltext(
                _CITEKEY, {"origin": "constructed", "parsed": rel, "chars": len(item.fulltext)}
            )

        prompt_ref = s.prompts.get(cs.PROMPT_ID).ref
        source = cs.load_source(ws, entry)
        src_sha = cs.sent_sha(source, ())
        pair = cs.CitingPair(
            citekey=_CITEKEY,
            file="sections/eval.tex",
            line=1,
            section=None,
            sentence=item.sentence,
            context=item.context,
        )
        key = cs.pair_key(pair, src_sha, prompt_ref)
        spec = {
            "key": key,
            "citekey": _CITEKEY,
            "paper_id": None,
            "job_id": f"eval:{item.id}",
            "refresh": False,
            "source_sha": src_sha,
            "sentence": item.sentence,
            "context": item.context,
            "work": "Constructed source",
            "locale": item.lang,
            "avoid_families": [],
            "idem": f"eval:{SET}:{item.id}",
        }
        res = await check_one(s, spec)
        return {
            "id": item.id,
            "lang": item.lang,
            "gold": item.label,
            "pred": res["verdict"],
            "basis": res.get("basis"),
            "reason": res.get("reason"),
            "weak_reason": res.get("weak_reason"),
            "proposed_verdict": res.get("proposed_verdict"),
            "called": bool(res.get("called")),
            "error": res.get("error_code"),
        }
    finally:
        if s is not None:
            usage.add(s)
        ws.close()


async def run(ds: Dataset[CiteSupportItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items), run_unit="items")
    env = ctx.env()
    if any(it.fulltext is not None or it.abstract is not None for it in items):
        env.require(ROLES)
    rows: list[dict[str, Any]] = []
    usage = LedgerUsage()
    for item in items:
        result.run_units += 1
        try:
            row = await _eval_one(ctx, item, usage)
        except Exception as exc:
            result.run_errors += 1
            row = {
                "id": item.id,
                "lang": item.lang,
                "gold": item.label,
                "pred": None,
                "basis": None,
                "reason": "runner_error",
                "weak_reason": None,
                "proposed_verdict": None,
                "called": False,
                "error": str(exc)[:300],
            }
        else:
            if row.get("reason") == "model_error":
                result.run_errors += 1
        rows.append(row)
        if row["pred"] != row["gold"]:
            result.failures.append(row)
    result.items = rows
    result.metrics = cite_support_metrics(rows)
    result.notes.append(
        "All items are constructed text (no real papers); metrics are baseline-only and say nothing "
        "about real-paper quality."
    )
    usage.apply(result)
    return finish(result, ctx, watch)
