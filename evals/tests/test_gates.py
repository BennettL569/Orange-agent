"""The gates are the initial thresholds of plan §5.14, verbatim; the regression comparison."""

from __future__ import annotations

from typing import Any

from orange_evals.gates import BASELINE_ONLY_SETS, GATES, compare_to_baseline, evaluate_gates


def test_gates_match_plan_table() -> None:
    table = {(g.set, g.metric): (g.op, g.threshold) for g in GATES}
    assert table == {
        ("review-rule", "rule_accuracy"): (">=", 1.0),
        ("review-rule", "defects_lost"): ("<=", 0.0),
        ("novelty-prior", "recall_at_10"): (">=", 0.8),
        ("novelty-fresh", "false_refutation_rate"): ("<=", 0.2),
        ("citation-fake", "detection_rate"): (">=", 1.0),
        ("citation-fake", "false_reject_rate"): ("<=", 0.02),
        ("ask-or-not", "ask_recall"): (">=", 0.9),
        # §5.14 "换措辞、换模型分别评分 … N、F 的标准差 ≤ 0.7", per point (P0-1 ③): worst card, both halves
        ("score-stability", "max_std_N"): ("<=", 0.7),
        ("score-stability", "max_std_F"): ("<=", 0.7),
        ("score-stability", "max_model_std_N"): ("<=", 0.7),
        ("score-stability", "max_model_std_F"): ("<=", 0.7),
        ("provenance", "unsourced_numbers"): ("<=", 0.0),
        # the same plan §5.14 gate, measured after the review job revised the paper
        ("provenance-review", "unsourced_numbers"): ("<=", 0.0),
    }


def test_evaluate_gates_pass_fail_info_na() -> None:
    res = evaluate_gates("citation-fake", {"detection_rate": 0.97, "false_reject_rate": 0.0}, runtime="demo")
    assert [(r.gate.metric, r.status) for r in res] == [
        ("detection_rate", "fail"),
        ("false_reject_rate", "pass"),
    ]
    # LLM-dependent metric under the DEMO runtime: computed, not enforced
    res = evaluate_gates("ask-or-not", {"ask_recall": 0.5}, runtime="demo")
    assert res[0].status == "info" and not res[0].enforced and not res[0].failed
    res = evaluate_gates("ask-or-not", {"ask_recall": 0.5}, runtime="real")
    assert res[0].status == "fail" and res[0].failed
    # retrieval recall does not depend on the LLM: enforced even under demo
    assert evaluate_gates("novelty-prior", {"recall_at_10": 0.7}, runtime="demo")[0].status == "fail"


def test_a_gate_that_cannot_be_computed_fails_where_it_is_enforced() -> None:
    res = {r.gate.metric: r for r in evaluate_gates("score-stability", {"max_std_N": 0.3}, runtime="real")}
    assert res["max_std_N"].status == "pass"
    assert res["max_std_F"].status == "n/a" and res["max_std_F"].failed  # not computed: not passed
    demo = evaluate_gates("ask-or-not", {"ask_recall": None}, runtime="demo")[0]
    assert demo.status == "n/a" and not demo.failed  # demo never enforces an LLM gate
    assert evaluate_gates("citation-fake", {}, runtime="demo")[0].failed  # rule-based: enforced
    assert evaluate_gates("ask-or-not", {"ask_recall": 0.95}, runtime="real")[0].to_json()["enforced"] is True


def _set(name: str, metrics: dict[str, Any], **meta: Any) -> dict[str, Any]:
    base = {
        "set": name,
        "status": "ok",
        "version": "v0",
        "n_items": 40,
        "items_digest": "d40",
        "runtime": "real",
    }
    if name in ("citation-fake", "novelty-prior", "novelty-fresh"):
        base |= {"literature_mode": "replay", "privacy": "keywords_only"}
    return base | meta | {"metrics": metrics}


def test_compare_to_baseline_flags_worse_gated_metrics_only() -> None:
    base = {
        "sets": [
            _set("citation-fake", {"detection_rate": 1.0, "false_reject_rate": 0.0, "n_fake": 30}),
            _set("score-stability", {"max_std_N": 0.5, "max_std_F": 0.5}),
        ]
    }
    cur = {
        "sets": [
            _set("citation-fake", {"detection_rate": 0.97, "false_reject_rate": 0.0, "n_fake": 31}),
            _set("score-stability", {"max_std_N": 0.45, "max_std_F": 0.6}),
        ]
    }
    out = compare_to_baseline(cur, base)
    assert {(r["set"], r["metric"]) for r in out["regressions"]} == {
        ("citation-fake", "detection_rate"),
        ("score-stability", "max_std_F"),
    }
    assert out["not_compared"] == []
    assert compare_to_baseline(cur, base, tolerance=0.2)["regressions"] == []
    skipped = {"sets": [{"set": "score-stability", "status": "skipped", "metrics": {}}]}
    assert compare_to_baseline(skipped, base) == {"regressions": [], "not_compared": []}


def test_demo_runs_never_compare_llm_metrics() -> None:
    """CI's eval-gate runs the DEMO runtime on base and PR: scripted LLM outputs that change with the
    card title are plumbing, never a quality regression (README: "reported as info, never enforced")."""
    base = {
        "runtime": "demo",
        "sets": [
            _set("ask-or-not", {"ask_recall": 1.0}, runtime="demo"),
            _set("score-stability", {"max_std_N": 0.462}, runtime="demo"),
            _set("citation-fake", {"detection_rate": 1.0, "false_reject_rate": 0.0}, runtime="demo"),
        ],
    }
    cur = {
        "runtime": "demo",
        "sets": [
            _set("ask-or-not", {"ask_recall": 0.95}, runtime="demo"),
            _set("score-stability", {"max_std_N": 0.5}, runtime="demo"),
            _set("citation-fake", {"detection_rate": 0.97, "false_reject_rate": 0.0}, runtime="demo"),
        ],
    }
    out = compare_to_baseline(cur, base)
    assert [(r["set"], r["metric"]) for r in out["regressions"]] == [("citation-fake", "detection_rate")]
    assert {(n["set"], n["metric"]) for n in out["not_compared"]} == {
        ("ask-or-not", "ask_recall"),
        ("score-stability", "max_std_N"),
    }
    assert all("demo" in n["reason"] for n in out["not_compared"])
    # one side real, the other demo: the LLM metric is not compared either
    real_cur = {"sets": [_set("ask-or-not", {"ask_recall": 0.5}, runtime="real")]}
    out = compare_to_baseline(real_cur, base)
    assert out["regressions"] == [] and out["not_compared"][0]["metric"] == "ask_recall"


def test_incomparable_runs_are_warned_about_not_compared() -> None:
    full = {"sets": [_set("citation-fake", {"detection_rate": 1.0, "false_reject_rate": 0.0})]}
    sample = {
        "sets": [
            _set(
                "citation-fake",
                {"detection_rate": 0.5, "false_reject_rate": 0.5},
                n_items=8,
                items_digest="d8",
                limit=8,
            )
        ]
    }
    out = compare_to_baseline(sample, full)
    assert out["regressions"] == []
    [nc] = out["not_compared"]
    assert nc["set"] == "citation-fake" and nc["reason"] == "not comparable"
    assert set(nc["differs"]) == {"n_items", "items_digest"}
    # another gold-set version
    v1 = {"sets": [_set("citation-fake", {"detection_rate": 0.5, "false_reject_rate": 0.0}, version="v1")]}
    assert set(compare_to_baseline(v1, full)["not_compared"][0]["differs"]) == {"version"}
    # live literature against a replayed baseline (a recording is a live run)
    live = {
        "sets": [
            _set("citation-fake", {"detection_rate": 0.5, "false_reject_rate": 0.0}, literature_mode="record")
        ]
    }
    assert set(compare_to_baseline(live, full)["not_compared"][0]["differs"]) == {"literature_mode"}
    # literature mode does not matter for sets that never search
    a = {"sets": [_set("ask-or-not", {"ask_recall": 0.8}, literature_mode=None)]}
    b = {"literature_mode": "replay", "sets": [_set("ask-or-not", {"ask_recall": 0.9})]}
    assert compare_to_baseline(a, b)["regressions"][0]["metric"] == "ask_recall"


def test_older_summaries_without_set_metadata_fall_back_to_run_level_fields() -> None:
    old = {
        "runtime": "demo",
        "literature_mode": "replay",
        "privacy": "keywords_only",
        "limit": None,
        "sets": [
            {
                "set": "citation-fake",
                "status": "ok",
                "version": "v0",
                "n_items": 95,
                "metrics": {"detection_rate": 1.0},
            }
        ],
    }
    cur = {
        "sets": [
            _set(
                "citation-fake",
                {"detection_rate": 0.97},
                n_items=95,
                items_digest="abc",
                runtime="demo",
                limit=None,
            )
        ]
    }
    assert [r["metric"] for r in compare_to_baseline(cur, old)["regressions"]] == ["detection_rate"]


def test_a_rerecorded_fixture_is_compared_unless_its_header_acknowledges_it() -> None:
    """Plan §5.14 "worse than main blocks": a PR that re-records a fixture is compared like any other
    change — every retrieval change needs new exchanges, so skipping re-recordings would exempt exactly
    the changes the gate is for. Only a fixture whose header names the baseline's recording as the one
    it replaces (``replaces``: digest → why, copied into the summary as ``fixture_replaces``) is a
    warning instead; a summary without a digest (older harness) is compared on the other fields."""
    base = {"sets": [_set("novelty-prior", {"recall_at_10": 0.3}, fixture_digest="aaaa")]}
    same = {"sets": [_set("novelty-prior", {"recall_at_10": 0.2}, fixture_digest="aaaa")]}
    assert [r["metric"] for r in compare_to_baseline(same, base)["regressions"]] == ["recall_at_10"]
    # re-recorded, not acknowledged: still compared, the drop blocks
    rerecorded = {"sets": [_set("novelty-prior", {"recall_at_10": 0.2}, fixture_digest="bbbb")]}
    out = compare_to_baseline(rerecorded, base)
    assert [r["metric"] for r in out["regressions"]] == ["recall_at_10"] and out["not_compared"] == []
    # a baseline (or a PR) summary without a digest: compared
    older = {"sets": [_set("novelty-prior", {"recall_at_10": 0.3})]}
    assert [r["metric"] for r in compare_to_baseline(rerecorded, older)["regressions"]] == ["recall_at_10"]
    assert [r["metric"] for r in compare_to_baseline(older | {}, {"sets": [_set("novelty-prior", {"recall_at_10": 0.4}, fixture_digest="aaaa")]})["regressions"]] == ["recall_at_10"]
    # acknowledged in the new fixture's header: a warning naming the reason
    acked = {
        "sets": [
            _set(
                "novelty-prior",
                {"recall_at_10": 0.2},
                fixture_digest="bbbb",
                fixture_replaces={"aaaa": "re-recorded with OpenAlex answers"},
            )
        ]
    }
    out = compare_to_baseline(acked, base)
    assert out["regressions"] == []
    assert set(out["not_compared"][0]["differs"]) == {"fixture_digest"}
    assert out["not_compared"][0]["rerecorded"] == "re-recorded with OpenAlex answers"
    # ... but only against the recording it names: a later amendment (another digest) is compared again
    later_base = {"sets": [_set("novelty-prior", {"recall_at_10": 0.3}, fixture_digest="bbbb")]}
    amended = {
        "sets": [
            _set("novelty-prior", {"recall_at_10": 0.2}, fixture_digest="cccc", fixture_replaces={"aaaa": "old"})
        ]
    }
    assert [r["metric"] for r in compare_to_baseline(amended, later_base)["regressions"]] == ["recall_at_10"]
    # live runs have no fixture: compared as before
    live_a = {"sets": [_set("novelty-prior", {"recall_at_10": 0.9}, literature_mode="live")]}
    live_b = {"sets": [_set("novelty-prior", {"recall_at_10": 0.8}, literature_mode="live")]}
    assert [r["metric"] for r in compare_to_baseline(live_b, live_a)["regressions"]] == ["recall_at_10"]


def test_review_rule_gates_are_offline_and_enforced_under_real() -> None:
    gates = evaluate_gates("review-rule", {"rule_accuracy": 1.0, "defects_lost": 0}, runtime="real")
    assert [(gate.gate.metric, gate.status, gate.enforced) for gate in gates] == [
        ("rule_accuracy", "pass", True),
        ("defects_lost", "pass", True),
    ]
    assert not any(gate.gate.needs_llm for gate in gates)


def test_cite_support_is_baseline_only_with_no_gate() -> None:
    assert "cite-support" in BASELINE_ONLY_SETS
    assert evaluate_gates("cite-support", {"accuracy": 0.0, "false_contradiction_rate": 1.0}, runtime="real") == []
