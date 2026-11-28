"""ask-or-not (plan §5.14, §5.5 clarification checklist, §5.6 asking rules).

Each description is written as the direction of a fresh scratch workspace and analysed with the
real ``analyze_direction_pipeline`` (``direction_clarifier.analyze`` + the code that decides coarse /
detailed and creates the blocking questions). The system "asked" when it

* created clarification questions (a detailed direction with missing items), or
* classified the direction as coarse (≥ 3 missing items: Orange then runs a domain scan and asks the
  scope question before exploring), or
* returned a free-form question (``NeedsInput``) instead of a checklist.

Gated: ``ask_recall`` (description level). Also reported: ask precision / F1, specificity on
well-specified descriptions, and checklist-item precision / recall against the labelled missing items.

An item whose analysis failed (model error, crash) counts as **not asked** and with no predicted
items (conservative for the gated recall); more than 10 % failed items make the set an error
(:data:`~orange_evals.runners.base.MAX_RUN_ERROR_RATIO`). LLM calls and cost come from the scratch
workspaces' budget ledgers (the scan of a coarse direction makes calls too).
"""

from __future__ import annotations

from typing import Any

from orange_evals.datasets import AskItem, Dataset
from orange_evals.metrics import ask_metrics
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import new_workspace, services_for

SET = "ask-or-not"


async def analyze_one(ctx: RunContext, item: AskItem, usage: LedgerUsage) -> dict[str, Any]:
    from orange_core.events import Actor
    from orange_core.explore.contracts import AnalyzeParams
    from orange_core.explore.pipelines import analyze_direction_pipeline
    from orange_core.jobs import InMemoryJobContext

    env = ctx.env()
    ws = new_workspace(ctx.scratch / SET / item.id, locale=item.lang)
    s = None
    try:
        s = services_for(ws, env)
        s.direction.set_text(item.text, expected_revision=s.direction.get().revision, actor=Actor.user("cli"))
        res = await analyze_direction_pipeline(
            InMemoryJobContext("local", ws.id), s, AnalyzeParams(job_id="local")
        )
        questions = []
        for qid in res.question_ids:
            q = s.questions.get(qid)
            questions.append(
                {
                    "id": qid,
                    "stage": q.stage,
                    "category": q.category.value,
                    "blocking": q.blocking,
                    "question": q.text,
                }
            )
        note_question = res.outcome == "blocked" and res.reason == "question_open"
        if res.outcome != "done" and not note_question:
            # the pipeline turns model / provider errors (OrangeError), budget stops and other blocks
            # into a result instead of raising: that is a failed analysis, not a decision
            return {
                "outcome": "error",
                "error": f"analyze pipeline outcome {res.outcome!r} ({res.reason})",
                "asked": False,
                "missing_predicted": None,
                "kind": res.kind,
                "questions": questions,
            }
        asked = bool(res.question_ids) or res.kind == "coarse" or note_question
        return {
            "outcome": res.outcome,
            "reason": res.reason,
            "kind": res.kind,
            "missing_predicted": None if note_question else list(res.missing),
            "asked": asked,
            "questions": questions,
            "non_blocking_questions": sum(1 for q in questions if not q["blocking"]),
        }
    finally:
        if s is not None:
            usage.add(s)
        ws.close()


async def run(ds: Dataset[AskItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items))
    env = ctx.env()
    env.require(["direction_clarifier"])
    rows = []
    usage = LedgerUsage()
    for n, item in enumerate(items, start=1):
        try:
            got = await analyze_one(ctx, item, usage)
        except Exception as exc:
            got = {
                "outcome": "error",
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "asked": False,
                "missing_predicted": None,
                "kind": None,
            }
        row = {
            "id": item.id,
            "lang": item.lang,
            "label": item.label,
            "missing_gold": list(item.missing),
            **got,
        }
        row["correct"] = row["asked"] == item.should_ask
        rows.append(row)
        ctx.log(
            f"  [{n}/{len(items)}] {item.id} ({item.label}): asked={row['asked']} kind={row.get('kind')} "
            f"missing={row.get('missing_predicted')} gold={item.missing}"
        )
    # errored items stay in: asked=False, no predicted items (conservative for the gated recall)
    metrics = ask_metrics(
        [r["missing_gold"] for r in rows], [r["asked"] for r in rows], [r["missing_predicted"] for r in rows]
    )
    errors = sum(1 for r in rows if r["outcome"] == "error")
    metrics["errors"] = errors
    for lang in ("en", "zh-CN"):
        sub = [r for r in rows if r["lang"] == lang]
        if sub:
            m = ask_metrics(
                [r["missing_gold"] for r in sub],
                [r["asked"] for r in sub],
                [r["missing_predicted"] for r in sub],
            )
            metrics[f"ask_recall_{lang}"] = m["ask_recall"]
            metrics[f"ask_precision_{lang}"] = m["ask_precision"]
    metrics["non_blocking_clarification_questions"] = sum(r.get("non_blocking_questions", 0) for r in rows)
    result.items = rows
    result.metrics = metrics
    result.failures = [
        {
            "id": r["id"],
            "what": (
                "did not ask although under-specified"
                if r["missing_gold"]
                else "asked although well-specified"
            )
            if r["outcome"] != "error"
            else "analysis failed (counted as not asked)",
            "missing_gold": r["missing_gold"],
            "missing_predicted": r.get("missing_predicted"),
            "kind": r.get("kind"),
            "error": r.get("error"),
        }
        for r in rows
        if not r["correct"] or r["outcome"] == "error"
    ]
    result.run_errors, result.run_units, result.run_unit = errors, len(rows), "items"
    result.config = {
        "pipeline": "analyze_direction_pipeline (direction_clarifier.analyze)",
        "asked_means": "clarification questions, or kind=coarse (scope question after scan), or NeedsInput",
        "errors_count_as": "not asked, no predicted items",
    }
    usage.apply(result)
    return finish(result, ctx, watch)
