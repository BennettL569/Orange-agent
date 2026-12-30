"""Offline gate for the deterministic reasoning-defect rule on 12 constructed cards.

Scripted reviewer and checker answers go through the real ``review_by_reasoning`` function. This
runner never calls ``ctx.env()`` and therefore builds no model environment and makes no model call,
including when the CLI is invoked with ``--runtime real``. It tests the code, not the prompts.
"""

from __future__ import annotations

import asyncio
import unicodedata
from collections.abc import Awaitable, Mapping, Sequence
from typing import Any

from orange_evals.datasets import Dataset, ReviewRuleItem
from orange_evals.runners.base import RunContext, SetResult, Stopwatch, finish

SET = "review-rule"


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def defects_lost(answers: Sequence[Mapping[str, Any]], defects: Sequence[Mapping[str, Any]]) -> int:
    """Scripted texts without an entry in the check: every statement, every proof of a defect called
    fatal, and every counterexample said to defeat the claim. A merged entry may carry several."""
    kept = [_normal(f"{defect['statement']}\n{defect['proof']}") for defect in defects]
    texts = [
        text
        for answer in answers
        for text in (
            *(defect["statement"] for defect in answer["defects"]),
            *(defect.get("proof") or "" for defect in answer["defects"] if defect.get("severity") == "fatal"),
            *(case["case"] for case in answer["counterexamples"] if case["effect"] == "defeats"),
        )
    ]
    return sum(not any(_normal(text) in entry for entry in kept) for text in texts)


async def _eval_one(item: ReviewRuleItem) -> dict[str, Any]:
    from orange_core.explore.pipelines import card_text, scrub_keys, works_text
    from orange_core.explore.reasoning_review import ReviewCall, ReviewInputs, review_by_reasoning

    works = [work.model_dump(mode="json") for work in item.works]
    verifiers = [
        {"model": f"eval:{reviewer.family}-model", "family": reviewer.family}
        for reviewer in item.scripted.reviewers
    ]
    panel = list(verifiers)
    by_model = {member["model"]: member["family"] for member in panel}

    async def ask(call: ReviewCall) -> dict[str, Any]:
        index = int(call.step.split(":", 1)[1])
        if call.prompt_id == "judge.reasoning_review":
            reviewer = item.scripted.reviewers[index]
            return {
                "output": reviewer.answer,
                "model": verifiers[index]["model"],
                "family": reviewer.family,
            }
        if call.prompt_id == "judge.defect_check":
            raiser = verifiers[index]["family"]
            if raiser not in item.scripted.checks:
                raise AssertionError(f"unscripted defect check for family {raiser!r} in {item.id}")
            return {
                "output": item.scripted.checks[raiser],
                "model": call.model,
                "family": by_model[call.model],
            }
        raise AssertionError(f"unexpected prompt {call.prompt_id!r}")

    async def gather(aws: Sequence[Awaitable[dict]]) -> list[dict]:
        return list(await asyncio.gather(*aws))

    allowed = {work["key"] for work in works}
    reviewed = await review_by_reasoning(
        ask,
        ReviewInputs(
            card=card_text(item.card.model_dump(mode="json")),
            works=works,
            works_text=works_text(works),
            scores="N=3.0, S=3.0, F=3.0, V=3.0, C=3.0",
            novelty="n_score=3; refuted_by=none; constructed item",
            limits="Use only the constructed data named in the card, with at most three seeds.",
        ),
        verifiers=verifiers,
        panel=panel,
        author_families=set(),
        scrub=lambda text: scrub_keys(text, allowed),
        gather=gather,
    )
    if reviewed is None:
        return {"id": item.id, "outcome": "aborted", "defects": [], "defects_lost": 1}
    check = reviewed.check
    lost = defects_lost([reviewer.answer for reviewer in item.scripted.reviewers], check["defects"])
    standing = [defect["kind"] for defect in check["defects"] if defect["state"] == "fatal"]
    correct = check["outcome"] == item.expected and (
        item.expected != "failed" or item.expected_kind in standing
    )
    return {
        "id": item.id,
        "lang": item.lang,
        "group": item.group,
        "expected": item.expected,
        "expected_kind": item.expected_kind,
        "outcome": check["outcome"],
        "standing_kinds": standing,
        "correct": correct,
        "defects_lost": lost,
        "defects": check["defects"],
        "counterexamples": check["counterexamples"],
    }


async def run(ds: Dataset[ReviewRuleItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items), run_unit="items")
    rows = []
    for item in items:
        result.run_units += 1
        row = await _eval_one(item)
        rows.append(row)
        if not row.get("correct"):
            result.failures.append(row)
    correct = sum(row.get("correct") is True for row in rows)
    groups: dict[str, dict[str, int]] = {}
    for row in rows:
        group = groups.setdefault(row["group"], {"n": 0, "correct": 0})
        group["n"] += 1
        group["correct"] += int(row.get("correct") is True)
    result.items = rows
    result.metrics = {
        "rule_accuracy": correct / len(rows) if rows else None,
        "defects_lost": sum(row["defects_lost"] for row in rows),
        "counts_per_group": {name: counts["n"] for name, counts in groups.items()},
        "groups": groups,
    }
    result.notes.append(
        "All points and works are constructed. Scripted answers test the deterministic rule, not prompt "
        "quality; no model environment is built and no model is called under demo, replay, or real runtime."
    )
    return finish(result, ctx, watch)
