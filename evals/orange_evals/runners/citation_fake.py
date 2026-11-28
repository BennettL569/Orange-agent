"""citation-fake: every labelled reference goes through ``LiteratureService.verify_reference`` (the
citation gate of plan §5.11). No LLM is involved, so the gate is enforced under every runtime."""

from __future__ import annotations

from collections import Counter
from typing import Any

from orange_evals.datasets import CitationItem, Dataset
from orange_evals.literature import open_literature
from orange_evals.metrics import CitationOutcome, citation_gate_metrics
from orange_evals.runners.base import RunContext, SetResult, Stopwatch, finish

SET = "citation-fake"


async def check_items(service: Any, items: list[CitationItem], log: Any = None) -> list[dict[str, Any]]:
    """Run the citation gate on each item; returns one JSON-safe row per item."""
    rows = []
    for n, item in enumerate(items, start=1):
        ref = item.reference
        row: dict[str, Any] = {
            "id": item.id,
            "label": item.label,
            "kind": item.kind,
            "difficulty": item.difficulty,
        }
        try:
            res = await service.verify_reference(
                title=ref.title,
                doi=ref.doi,
                arxiv=ref.arxiv,
                authors=ref.authors or None,
                year=ref.year,
                dblp=ref.dblp,
            )
        except Exception as exc:  # a crash of the gate is a finding, not a reason to stop the run
            row.update(
                verified=False, exists=False, blocking=["exception"], error=f"{type(exc).__name__}: {exc}"
            )
        else:
            row.update(
                verified=res.verified,
                exists=res.exists,
                method=res.method.value,
                score=res.score,
                work_key=res.work.key if res.work else None,
                work_title=res.work.title if res.work else None,
                blocking=[i.code.value for i in res.issues if i.blocking],
                warnings=[i.code.value for i in res.issues if not i.blocking],
                lookups=len(res.lookups),
            )
        outcome = CitationOutcome(item.label, bool(row["verified"]), tuple(row["blocking"]))
        row["inconclusive"] = outcome.inconclusive
        if item.label == "real":
            row["correct"] = outcome.verified
        else:
            row["correct"] = not outcome.verified and not outcome.inconclusive
        rows.append(row)
        if log is not None:
            mark = "ok " if row["correct"] else ("?? " if row["inconclusive"] else "XX ")
            log(
                f"  [{n}/{len(items)}] {mark}{item.id} {item.label}/{item.kind}: verified={row['verified']} "
                f"blocking={','.join(row['blocking']) or '-'}"
            )
    return rows


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes = [CitationOutcome(r["label"], bool(r["verified"]), tuple(r["blocking"])) for r in rows]
    metrics = citation_gate_metrics(outcomes)
    by_kind: dict[str, dict[str, int]] = {}
    for r in rows:
        k = by_kind.setdefault(f"{r['label']}/{r['kind']}", {"n": 0, "correct": 0})
        k["n"] += 1
        k["correct"] += int(bool(r["correct"]))
    metrics["by_kind"] = dict(sorted(by_kind.items()))
    metrics["blocking_codes_on_fakes"] = dict(
        Counter(c for r in rows if r["label"] == "fake" for c in r["blocking"]).most_common()
    )
    return metrics


def failure_rows(rows: list[dict[str, Any]], items: list[CitationItem]) -> list[dict[str, Any]]:
    by_id = {it.id: it for it in items}
    out = []
    for r in rows:
        if r["correct"]:
            continue
        it = by_id[r["id"]]
        what = (
            "real reference rejected"
            if it.label == "real"
            else (
                "fake rejected only for run-level reasons" if r["inconclusive"] else "fake reference ACCEPTED"
            )
        )
        out.append(
            {
                "id": it.id,
                "what": what,
                "kind": it.kind,
                "claimed": it.reference.model_dump(exclude_none=True, exclude_defaults=True),
                "matched": r.get("work_key"),
                "matched_title": r.get("work_title"),
                "title_score": r.get("score"),
                "blocking": r["blocking"],
                "note": it.note,
            }
        )
    return out


async def run(ds: Dataset[CitationItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items))
    lit = open_literature(
        SET,
        ctx.literature_mode,
        scratch=ctx.scratch / SET,
        privacy=ctx.privacy,
        fixtures_dir=ctx.fixtures_dir,
    )
    try:
        rows = await check_items(lit.service, items, ctx.log)
    finally:
        await lit.aclose()
    result.items = rows
    result.metrics = summarize(rows)
    result.failures = failure_rows(rows, items)
    result.config = {"literature": lit.describe(), "llm": "none (citation gate is rule-based)"}
    return finish(result, ctx, watch)
