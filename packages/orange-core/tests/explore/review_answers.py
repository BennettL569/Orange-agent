"""Scripted answers for scenarios originally expressed as reviewer pass flags."""

from collections import Counter
from collections.abc import Sequence
from typing import Any


class ReviewScript:
    """``flags`` in the order (pass, reviewer of the demo panel). Reviewers run in parallel and may be
    called in any order, so an answer is looked up by the family that asks. Missing flags pass."""

    FAMILIES = ("gpt", "claude", "qwen")

    def __init__(self, flags: Sequence[bool], *, reviewers: int = 2) -> None:
        self.flags = list(flags)
        self.reviewers = reviewers
        self.asked: Counter[str] = Counter()

    def next(self, model: str) -> tuple[int, bool]:
        """The position in ``flags`` that belongs to this call, and its flag."""
        family = next(f for f in self.FAMILIES if f in model)
        index = self.asked[family] * self.reviewers + self.FAMILIES.index(family)
        self.asked[family] += 1
        return index, self.flags[index] if index < len(self.flags) else True

    def split(self) -> bool:
        """Whether the reviewers of the last pass disagreed."""
        start = (max(self.asked.values()) - 1) * self.reviewers
        return len(set(self.flags[start : start + self.reviewers])) == 2


def review_answer(base: dict, passes: bool, argument: str = "") -> dict[str, Any]:
    statement = argument or "The comparison cannot distinguish the two hypotheses."
    return {
        **base,
        "argument": argument or base["argument"],
        "defects": []
        if passes
        else [
            {
                "severity": "fatal",
                "kind": "test_cannot_tell",
                "statement": statement,
                "proof": "The two arms use identical inputs and operations, giving identical outputs on every trial.",
            }
        ],
        "counterexamples": [],
    }


def check_answer(verdict: str = "holds") -> dict[str, Any]:
    return {
        "answers": [
            {
                "n": 1,
                "verdict": verdict,
                "reasoning": "Both arms receive exactly the same observations.",
            }
        ]
    }
