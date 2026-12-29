"""Unit tests of the metric implementations (pure functions)."""

from __future__ import annotations

import math

import pytest
from orange_evals.metrics import (
    CitationOutcome,
    ask_metrics,
    citation_gate_metrics,
    cite_support_metrics,
    count_unsourced_numbers,
    false_refutation_rate,
    hit_at_k,
    recall_at_k,
    sample_std,
    stability_metrics,
)


def test_hit_at_k_uses_any_alias_and_respects_k() -> None:
    ranked = [{"doi:10.1/a"}, {"arxiv:1234.5678", "doi:10.1/b"}, {"doi:10.1/c"}]
    assert hit_at_k(ranked, {"doi:10.1/b"}, k=10) == 2
    assert hit_at_k(ranked, {"arxiv:1234.5678"}, k=2) == 2
    assert hit_at_k(ranked, {"doi:10.1/c"}, k=2) is None
    assert hit_at_k([], {"x"}) is None


def test_recall_at_k() -> None:
    assert recall_at_k([1, 10, 11, None], k=10) == 0.5
    assert recall_at_k([None, None]) == 0.0
    assert recall_at_k([]) is None


def test_false_refutation_rate() -> None:
    assert false_refutation_rate([True, False, False, False, False]) == 0.2
    assert false_refutation_rate([]) is None


def test_citation_gate_metrics_counts_conservatively() -> None:
    outcomes = [
        CitationOutcome("real", True),
        CitationOutcome("real", False, ("year_mismatch",)),  # false reject
        CitationOutcome("real", False, ("source_error",)),  # inconclusive -> still a false reject
        CitationOutcome("fake", False, ("not_found",)),  # detected
        CitationOutcome("fake", False, ("offline",)),  # inconclusive -> NOT a detection
        CitationOutcome("fake", True),  # accepted fake
    ]
    m = citation_gate_metrics(outcomes)
    assert m["n_real"] == 3 and m["n_fake"] == 3
    assert m["detected"] == 1 and m["detection_rate"] == pytest.approx(1 / 3)
    assert m["false_rejects"] == 2 and m["false_reject_rate"] == pytest.approx(2 / 3)
    assert m["inconclusive"] == 2


def test_citation_outcome_inconclusive_rules() -> None:
    assert CitationOutcome("fake", False, ("source_error", "retraction_unchecked")).inconclusive
    assert not CitationOutcome("fake", False, ("source_error", "not_found")).inconclusive
    assert not CitationOutcome("real", True).inconclusive


def test_ask_metrics_description_and_item_level() -> None:
    gold = [["data", "metric"], [], ["compute"], []]
    asked = [True, True, False, False]
    pred = [["data"], ["method"], [], None]
    m = ask_metrics(gold, asked, pred)
    assert m["confusion"] == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}
    assert m["ask_recall"] == 0.5 and m["ask_precision"] == 0.5
    assert m["no_ask_specificity"] == 0.5
    # items: tp=data, fp=method, fn=metric+compute
    assert m["item_confusion"] == {"tp": 1, "fp": 1, "fn": 2}
    assert m["item_recall"] == pytest.approx(1 / 3)
    with pytest.raises(ValueError):
        ask_metrics(gold, asked[:2], pred)


def test_ask_metrics_none_prediction_counts_as_no_items() -> None:
    m = ask_metrics([["data"]], [True], [None])
    assert m["ask_recall"] == 1.0 and m["item_recall"] == 0.0


def test_sample_std() -> None:
    assert sample_std([3.0]) is None
    assert sample_std([2.0, 3.0, 4.0]) == pytest.approx(1.0)
    assert sample_std([3, 3, 3]) == 0.0


def test_stability_metrics_mean_and_max_over_cards() -> None:
    per_card = {
        "a": [{"N": 2, "F": 3}, {"N": 3, "F": 3}, {"N": 4, "F": 3}],  # std N = 1.0
        "b": [{"N": 3, "F": 2}, {"N": 3, "F": 3}, {"N": 3, "F": 4}],  # std F = 1.0
    }
    m = stability_metrics(per_card, ("N", "F"))
    assert m["per_dimension"]["N"]["mean_std"] == pytest.approx(0.5)
    assert m["per_dimension"]["N"]["max_std"] == pytest.approx(1.0)
    assert m["per_dimension"]["N"]["cards_over_0.7"] == 1
    assert m["per_card"]["b"]["F"] == pytest.approx(1.0)
    assert m["incomplete"] == []


def test_stability_gate_number_is_the_worst_card_not_the_mean() -> None:
    """P0-1 ③ is per point: four stable cards must not hide one unstable card."""
    per_card = {f"c{i}": [{"N": 3}, {"N": 3}, {"N": 4}] for i in range(4)}  # std 0.577 each
    per_card["bad"] = [{"N": 3}, {"N": 3}, {"N": 5}]  # std 1.155
    m = stability_metrics(per_card, ("N",), expected=3)["per_dimension"]["N"]
    assert m["mean_std"] == pytest.approx(0.6928, abs=1e-4)  # the mean would pass 0.7 ...
    assert m["max_std"] == pytest.approx(1.1547, abs=1e-4)  # ... the gated maximum does not
    assert m["cards_over_0.7"] == 1


def test_stability_metrics_incomplete_card_makes_the_gate_uncomputable() -> None:
    per_card = {"a": [{"N": 2}, {"N": 3}, {"N": 4}], "b": [{"N": 3}, {}, {"N": 3}]}  # b: one wording failed
    m = stability_metrics(per_card, ("N",), expected=3)
    assert m["per_card"]["b"]["N"] is None and m["incomplete"] == ["b"]
    assert m["per_dimension"]["N"]["max_std"] is None  # an unscored card cannot pass the gate
    assert m["per_dimension"]["N"]["mean_std"] == pytest.approx(1.0)  # informational, complete cards
    # without ``expected`` two values still give a std
    assert stability_metrics(per_card, ("N",))["per_card"]["b"]["N"] == 0.0


def test_stability_metrics_ignores_missing_dimensions() -> None:
    m = stability_metrics({"a": [{"N": 2}, {}]}, ("N",))
    assert m["per_dimension"]["N"]["mean_std"] is None
    assert m["per_dimension"]["N"]["max_std"] is None
    assert m["per_card"]["a"]["N"] is None


def test_count_unsourced_numbers() -> None:
    text = (
        "Our method improves accuracy by 4.2% over the baseline. "
        "The previous best was 81.3 [@smith2024]. "
        "We ran 3 seeds [run:R0007]. "
        "As shown in Table 2 and since 2019, results hold. "
        "误差降低了 12%。"
    )
    out = count_unsourced_numbers(text)
    assert out["unsourced_numbers"] == 2
    assert "4.2%" in out["examples"] and "12%" in out["examples"]
    assert count_unsourced_numbers("No numbers here.")["unsourced_numbers"] == 0
    assert count_unsourced_numbers("Speed-up of 10x \\cite{a}.")["unsourced_numbers"] == 0


def test_count_unsourced_numbers_years_only_in_a_year_context() -> None:
    out = count_unsourced_numbers("We train on 2048 tokens with batch size 1024 for 2000 GPU-hours.")
    assert out["unsourced_numbers"] == 3 and out["examples"] == ["2048", "1024", "2000"]
    years = (
        "Introduced in 2017 and refined since 2019, published in March 2021 (Smith et al., 2020) and "
        "(2019a); He et al. 2016 showed it in 2019-2021. 该方法于 2018 年提出。"
    )
    assert count_unsourced_numbers(years) == {"unsourced_numbers": 0, "examples": []}
    # abbreviations do not end a sentence: "Fig. 3" stays a figure reference
    assert count_unsourced_numbers("As shown in Fig. 3, it works. Eq. 2 holds.")["unsourced_numbers"] == 0
    assert count_unsourced_numbers("A context of (batch 2048).")["unsourced_numbers"] == 1


def test_metric_values_are_finite_floats() -> None:
    m = citation_gate_metrics([CitationOutcome("real", True), CitationOutcome("fake", False, ("not_found",))])
    assert all(math.isfinite(m[k]) for k in ("detection_rate", "false_reject_rate"))


def test_cite_support_metrics() -> None:
    rows = [
        {"gold": "supported", "pred": "supported", "reason": None},
        {"gold": "supported", "pred": "contradicted", "reason": None},  # false contradiction
        {"gold": "contradicted", "pred": "contradicted", "reason": None},
        {"gold": "partly_supported", "pred": "cannot_check", "reason": "quote_not_found"},  # lowered
        {"gold": "cannot_check", "pred": "cannot_check", "reason": "no_passage"},
    ]
    m = cite_support_metrics(rows)
    assert m["n_items"] == 5
    assert m["accuracy"] == pytest.approx(3 / 5)
    assert m["per_verdict"]["supported"]["precision"] == 1.0
    assert m["per_verdict"]["supported"]["recall"] == 0.5
    assert m["per_verdict"]["contradicted"]["precision"] == 0.5
    assert m["per_verdict"]["contradicted"]["recall"] == 1.0
    assert m["false_contradictions"] == 1
    assert m["false_contradiction_rate"] == pytest.approx(1 / 4)
    assert m["quote_lowered"] == 1
    assert m["quote_lowered_rate"] == pytest.approx(1 / 5)
