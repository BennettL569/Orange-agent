"""Run one independent reasoning review pass with injected, metered calls and cancellation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from orange_core.explore.schemas import DefectChecks, ReasoningDefects
from orange_core.points import review_rule
from orange_core.points.model import ReviewCounterexample, ReviewDefect
from orange_core.prompts import fence


@dataclass(frozen=True)
class ReviewInputs:
    card: str
    works: Sequence[dict]
    works_text: str
    scores: str
    novelty: str
    limits: str


@dataclass(frozen=True)
class ReviewCall:
    step: str
    prompt_id: str
    vars: dict
    output_type: type[BaseModel]
    model: str
    avoid_families: tuple[str, ...] | None = None


@dataclass(frozen=True)
class ReviewResult:
    reviews: list[dict]
    check: dict
    upgrade: str
    invented: list[int]


Scrub = Callable[[str], tuple[str, list[str]]]


def _clean(answer: Mapping, sources: Mapping[str, Mapping], scrub: Scrub) -> tuple[dict, int]:
    linked = {link["key"] for link in answer["literature_chain"]}
    linked.update(d["work_key"] for d in answer["defects"] if d.get("work_key"))
    invented = {k for k in linked if not review_rule.source_key(k, sources)}

    def clean(text: str) -> str:
        value, removed = scrub(text)
        invented.update(removed)
        return value

    def clean_quote(defect: Mapping) -> str:
        """A sentence that stands in the named work may itself name a paper that is not listed."""
        quote = defect.get("quote", "")
        key = review_rule.source_key(defect.get("work_key", ""), sources)
        return quote if key and review_rule.quoted(quote, sources[key]) else clean(quote)

    return {
        "argument": clean(answer["argument"]),
        "upgrade_experiment": clean(answer.get("upgrade_experiment", "")).strip(),
        "counterexamples": [{**e, "case": clean(e["case"])} for e in answer["counterexamples"]],
        "defects": [
            {
                **d,
                **{k: clean(d.get(k, "")) for k in ("statement", "proof", "repair")},
                "quote": clean_quote(d),
            }
            for d in answer["defects"]
        ],
    }, len(invented)


async def review_by_reasoning(
    ask: Callable[[ReviewCall], Awaitable[dict]],
    inputs: ReviewInputs,
    *,
    verifiers: Sequence[Mapping],
    panel: Sequence[Mapping],
    author_families: Collection[str],
    scrub: Scrub,
    gather: Callable[[Sequence[Awaitable[dict]]], Awaitable[list[dict]]],
    before_checks: Callable[[], Awaitable[Any]] | None = None,
) -> ReviewResult | None:
    data = {"card": fence(inputs.card), "works": fence(inputs.works_text)}
    variables = {
        **data,
        "scores": inputs.scores,
        "novelty": fence(inputs.novelty),
        "mve_limits": fence(inputs.limits),
    }
    responses = await gather(
        [
            ask(ReviewCall(f"reason:{k}", "judge.reasoning_review", variables, ReasoningDefects, m["model"]))
            for k, m in enumerate(verifiers)
        ]
    )
    # Fallbacks can give two reviewers the same family. Keep both lists, but count the
    # actual family once and batch its claims under the first reviewer's step number.
    indices: dict[str, int] = {}
    accepted = []
    for k, (member, response) in enumerate(zip(verifiers, responses, strict=True)):
        if response.get("error") or not response.get("output"):
            continue
        model = response.get("model") or member["model"]
        family = response.get("family") or (member["family"] if model == member["model"] else "")
        if family:
            indices.setdefault(family, k)
            accepted.append((model, family, response["output"]))
    if len(indices) < 2:
        return None

    sources = {w["key"]: w for w in inputs.works}
    answers: list[tuple[str, dict]] = []
    reviews: list[dict] = []
    invented = []
    examples = []
    for model, family, output in accepted:
        answer, count = _clean(output, sources, scrub)
        answers.append((family, answer))
        reviews.append({"model": model, "family": family, "rationale": answer["argument"]})
        invented.append(count)
        examples.extend(ReviewCounterexample(family=family, **e) for e in answer["counterexamples"])

    defects = review_rule.collect_defects(answers, inputs.works)
    batches: list[tuple[list[ReviewDefect], Mapping, ReviewCall]] = []
    for family, k in indices.items():
        claims = review_rule.claims_of(defects, family)
        if not claims:
            continue
        others = tuple(dict.fromkeys(f for d in claims for f in d.raised_by[1:]))
        checker = review_rule.pick_checker(panel, family, author_families, co_raisers=others)
        if checker is None:
            defects = review_rule.apply_check(defects, claims, None, model="", family="")
            continue
        avoid = (family, *(f for f in others if f != checker["family"]))
        call = ReviewCall(
            f"check:{k}",
            "judge.defect_check",
            {**data, "claims": review_rule.claims_text(claims)},
            DefectChecks,
            checker["model"],
            avoid,
        )
        batches.append((claims, checker, call))
    if batches:
        if before_checks:
            await before_checks()
        results = await gather([ask(call) for _, _, call in batches])
        for (claims, checker, call), result in zip(batches, results, strict=True):
            family = result.get("family") or checker["family"]
            output = result.get("output")
            if result.get("error") or family in (call.avoid_families or ()):
                output = None
            if output is not None:
                output = {
                    "answers": [
                        {
                            **a,
                            "reasoning": scrub(a.get("reasoning", ""))[0],
                            "repair": scrub(a.get("repair", ""))[0],
                        }
                        for a in output["answers"]
                    ]
                }
            defects = review_rule.apply_check(
                defects,
                claims,
                output,
                model=result.get("model") or checker["model"],
                family=family,
            )

    check = review_rule.finish_check(defects, examples)
    upgrades = []
    for review, (family, answer) in zip(reviews, answers, strict=True):
        review["passed"] = review_rule.review_passed(check, family)
        if upgrade := answer["upgrade_experiment"]:
            upgrades.append((review["passed"], upgrade))
    upgrade = next((text for passed, text in upgrades if passed), upgrades[0][1] if upgrades else "")
    return ReviewResult(reviews, check.model_dump(mode="json"), upgrade, invented)
