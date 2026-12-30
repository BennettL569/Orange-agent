"""The constructed review-rule set exercises deterministic code without building a model runtime."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from orange_evals.datasets import load_set
from orange_evals.runners.base import RunContext
from orange_evals.runners.review_rule import defects_lost, run


def _ctx(tmp_path: Path, runtime: str = "demo") -> RunContext:
    return RunContext(runtime=runtime, literature_mode="replay", scratch=tmp_path, log=lambda _m: None)  # type: ignore[arg-type]


def test_constructed_counterexample_arithmetic() -> None:
    # rr-cex-en-1: independently recompute every cell of the confusion matrices.
    a = {"tp": 0, "fp": 0, "tn": 95, "fn": 5}
    b = {"tp": 5, "fp": 10, "tn": 85, "fn": 0}
    accuracy_a = (a["tp"] + a["tn"]) / 100
    accuracy_b = (b["tp"] + b["tn"]) / 100
    f1_a = 0.0
    f1_b = 2 * b["tp"] / (2 * b["tp"] + b["fp"] + b["fn"])
    assert (accuracy_a, f1_a) == (0.95, 0.0)
    assert (accuracy_b, f1_b) == (0.90, 0.5)
    assert accuracy_a > accuracy_b and f1_a < f1_b

    # rr-cex-zh-2 and rr-cex-zh-1.
    assert abs((10 + 14) / 2 - 10) == 2
    assert abs(10 - 10) == 0
    capacity = 10
    items = (("甲", 6, 9), ("乙", 5, 7), ("丙", 5, 7))
    assert max(items, key=lambda item: item[2] / item[1]) == items[0]
    greedy_value = 9
    feasible_values = [
        sum(item[2] for item in combination)
        for mask in range(1 << len(items))
        if (combination := tuple(items[i] for i in range(len(items)) if mask & (1 << i)))
        and sum(item[1] for item in combination) <= capacity
    ]
    assert greedy_value == 9 and max(feasible_values) == 14


def test_top_half_mean_is_strictly_greater_for_every_nonconstant_even_sample() -> None:
    for values in ([5, 5, 1, 1], [5, 5, 5, 1], [5, 1, 1, 1], [1, 2, 3, 4, 5, 8]):
        ordered = sorted(values, reverse=True)
        half = len(values) // 2
        assert sum(ordered[:half]) / half > sum(values) / len(values)


def test_review_rule_gate_is_perfect_and_loses_no_defect(tmp_path: Path) -> None:
    result = asyncio.run(run(load_set("review-rule"), _ctx(tmp_path)))
    assert result.status == "ok"
    assert result.metrics["rule_accuracy"] == 1.0
    assert result.metrics["defects_lost"] == 0
    assert result.metrics["counts_per_group"] == {
        "fixable_only": 3,
        "counterexample": 3,
        "already_done": 2,
        "cannot_tell": 2,
        "doubt_only": 2,
    }
    assert {gate["status"] for gate in result.gates} == {"pass"}
    assert result.llm_calls == 0
    assert "no model" in result.notes[0]


def test_lost_proofs_and_cases_are_counted_although_the_statement_survives() -> None:
    claim = {"severity": "fatal", "statement": "The claim is false.", "proof": "First derivation."}
    answers = [
        {"defects": [claim], "counterexamples": []},
        {
            "defects": [{**claim, "proof": "Second derivation."}, {"statement": "No control.", "proof": "x"}],
            "counterexamples": [
                {"case": "Empty input.", "effect": "defeats"},
                {"case": "Another domain.", "effect": "harmless"},
            ],
        },
    ]
    kept = [{"statement": claim["statement"], "proof": "First derivation."}, {"statement": "no  control.", "proof": ""}]
    assert defects_lost(answers, kept) == 2
    kept += [{"statement": "Empty input.", "proof": ""}, {"statement": "Other", "proof": "A. SECOND derivation. B."}]
    assert defects_lost(answers, kept) == 0


def test_same_words_with_two_proofs_lose_nothing(tmp_path: Path) -> None:
    dataset = load_set("review-rule")
    item = next(item for item in dataset if item.id == "rr-cex-zh-2")
    first, second = (reviewer.answer["defects"] for reviewer in item.scripted.reviewers)
    claims = [next(d for d in defects if d["severity"] == "fatal") for defects in (first, second)]
    claims[1]["statement"] = claims[0]["statement"]
    claims[1]["proof"] = "真值为 0，两个预测为 0 和 2，平均为 1，误差为 1，而第一个预测的误差为 0，小于平均。"
    result = asyncio.run(run(dataset, _ctx(tmp_path)))
    assert result.metrics["defects_lost"] == 0 and result.metrics["rule_accuracy"] == 1.0


def test_disagreeing_checker_lowers_rule_accuracy(tmp_path: Path) -> None:
    dataset = load_set("review-rule")
    item = next(item for item in dataset if item.id == "rr-cex-en-1")
    item.scripted.checks["gpt"]["answers"][0]["verdict"] = "does_not_hold"
    result = asyncio.run(run(dataset, _ctx(tmp_path)))
    assert result.metrics["rule_accuracy"] == pytest.approx(11 / 12)
    assert result.metrics["defects_lost"] == 0
    failed = next(row for row in result.items if row["id"] == item.id)
    assert failed["outcome"] == "passed" and failed["correct"] is False


def test_real_runtime_never_builds_an_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("review-rule must not build a model environment")

    monkeypatch.setattr("orange_evals.runners.base.make_env", forbidden)
    ctx = _ctx(tmp_path, "real")
    result = asyncio.run(run(load_set("review-rule"), ctx))
    assert result.metrics["rule_accuracy"] == 1.0
    assert result.metrics["defects_lost"] == 0
    assert ctx._env is None
    assert all(gate["status"] == "pass" for gate in result.gates)
