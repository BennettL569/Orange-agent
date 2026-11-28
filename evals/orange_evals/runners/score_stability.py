"""score-stability (plan §5.14 "同一个研究点，换措辞、换模型分别评分"; M0 P0-1 ③): the same research
point written three ways is scored by the full judge panel (``judge.score_v1/v2/v3`` rotated over the
panel members, as in the explore pipeline).

Per card this gives a wording × judge matrix of scores. Two spreads, each a sample standard
deviation (n − 1):

* **wording** — across the three wordings of the panel mean (the score stored on a point);
* **model** — across the panel members of each member's mean over the three wordings (the prompt
  variant is tied to the member, as in the pipeline).

Gated, per plan: ``max_std_N`` / ``max_std_F`` and ``max_model_std_N`` / ``max_model_std_F`` — the
**largest** per-card spread (every point must stay ≤ 0.7; P0-1 ③ states the criterion per point).
A card that could not be scored in every wording (or by every member) has no spread, and the gated
maximum is then ``None`` (``n/a``, which fails under ``--runtime real``). Also reported: the mean
over cards, the cards above 0.7, the other dimensions. Failed judge calls are counted; more than
10 % make the set an error.

To isolate the effect of wording, every call gets the same novelty context ("no screen was run")
and no retrieved works.
"""

from __future__ import annotations

from typing import Any

from orange_evals import adapters
from orange_evals.datasets import Dataset, StabilityItem
from orange_evals.metrics import stability_metrics
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import new_workspace, services_for

SET = "score-stability"
DIMS = ("N", "S", "F", "V", "C")
NOVELTY_CONTEXT = (
    "No novelty screen was run for this evaluation and no works were retrieved; judge N from the card alone."
)


def _mean(rows: list[dict[str, Any]]) -> dict[str, float]:
    ok = [r for r in rows if "error" not in r]
    return {d: round(sum(r[d] for r in ok) / len(ok), 4) for d in DIMS} if ok else {}


async def run(ds: Dataset[StabilityItem], ctx: RunContext) -> SetResult:
    from orange_core.explore.schemas import JudgeScores

    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items))
    env = ctx.env()
    env.require(["judge"], panel=True)
    ws = new_workspace(ctx.scratch / SET / "ws")
    usage = LedgerUsage()
    calls = 0
    rows: list[dict[str, Any]] = []
    by_wording: dict[str, list[dict[str, float]]] = {}
    by_model: dict[str, list[dict[str, float]]] = {}
    panel: list[Any] = []
    try:
        s = services_for(ws, env)
        panel = list(s.judge_panel())
        constraints = adapters.constraints_text(s)
        for n, item in enumerate(items, start=1):
            wordings = []
            matrix: list[list[dict[str, Any]]] = []  # [wording][member]
            for p, card in enumerate(item.paraphrases):
                judges: list[dict[str, Any]] = []
                for j, member in enumerate(panel):
                    call = s.make_call(
                        "judge",
                        f"judge.score_v{j % 3 + 1}",
                        {
                            "card": adapters.card_text(card.as_card()),
                            "novelty": NOVELTY_CONTEXT,
                            "works": adapters.works_text([]),
                            "constraints": constraints,
                        },
                        JudgeScores,
                        attribution=s.attribution("judge", stage="eval"),
                        model_override=member,
                    )
                    calls += 1
                    try:
                        res = await s.runtime.run(call)
                    except Exception as exc:
                        judges.append({"model": member.ref, "error": f"{type(exc).__name__}: {exc}"[:200]})
                        continue
                    out = res.output
                    if out is None:
                        judges.append({"model": member.ref, "error": "no output"})
                        continue
                    judges.append(
                        {
                            "model": res.model.ref,
                            "prompt_ref": res.prompt_ref,
                            **{d: getattr(out, d).value for d in DIMS},
                        }
                    )
                matrix.append(judges)
                wordings.append({"paraphrase": p, "panel_mean": _mean(judges), "judges": judges})
            by_wording[item.id] = [w["panel_mean"] for w in wordings]
            by_model[item.id] = [_mean([row[j] for row in matrix]) for j in range(len(panel))]
            rows.append({"id": item.id, "field": item.field, "wordings": wordings})
            ctx.log(
                f"  [{n}/{len(items)}] {item.id}: "
                + " | ".join(" ".join(f"{d}={w['panel_mean'].get(d)}" for d in DIMS) for w in wordings)
            )
        usage.add(s)
    finally:
        ws.close()
    wording = stability_metrics(by_wording, DIMS, expected=3)
    model = stability_metrics(by_model, DIMS, expected=len(panel) or None)
    metrics: dict[str, Any] = {}
    for d in DIMS:
        metrics[f"max_std_{d}"] = wording["per_dimension"][d]["max_std"]
    for d in DIMS:
        metrics[f"max_model_std_{d}"] = model["per_dimension"][d]["max_std"]
    for d in DIMS:
        metrics[f"mean_std_{d}"] = wording["per_dimension"][d]["mean_std"]
        metrics[f"mean_model_std_{d}"] = model["per_dimension"][d]["mean_std"]
        metrics[f"cards_over_0.7_{d}"] = wording["per_dimension"][d]["cards_over_0.7"]
        metrics[f"model_cards_over_0.7_{d}"] = model["per_dimension"][d]["cards_over_0.7"]
    judge_errors = sum(1 for r in rows for w in r["wordings"] for jd in w["judges"] if "error" in jd)
    metrics["judge_errors"] = judge_errors
    metrics["cards_incomplete"] = sorted(set(wording["incomplete"]) | set(model["incomplete"]))
    metrics["per_card_std"] = wording["per_card"]
    metrics["per_card_model_std"] = model["per_card"]
    result.items = rows
    result.metrics = metrics
    result.failures = [
        {
            "id": cid,
            "what": f"changing the {what} moves the score by more than 0.7 (sample std)",
            "std": {d: v for d, v in row.items() if v is not None and v > 0.7},
        }
        for what, stab in (("wording", wording), ("model", model))
        for cid, row in stab["per_card"].items()
        if any(v is not None and v > 0.7 for v in row.values())
    ] + [
        {"id": cid, "what": "not scored in every wording / by every panel member (judge errors)"}
        for cid in metrics["cards_incomplete"]
    ]
    result.run_errors, result.run_units, result.run_unit = judge_errors, calls, "judge calls"
    usage.apply(result)
    result.config.update(
        {
            "panel": [m.ref for m in panel] if items else [],
            "novelty_context": NOVELTY_CONTEXT,
            "std": "sample std (n-1); wording: across the 3 wordings' panel means; model: across the "
            "members' means over the wordings; gated: the maximum over cards",
            "adapter_fallbacks": list(adapters.uses_fallback),
        }
    )
    return finish(result, ctx, watch)
