"""Scripted answers for scenarios originally expressed as reviewer pass flags."""

from typing import Any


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
