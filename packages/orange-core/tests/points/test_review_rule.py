"""Black-box examples for the reasoning decision, independent of routing and prompts."""

import pytest
from orange_core.points.model import ReviewCounterexample, open_fixes
from orange_core.points.review_rule import (
    apply_check,
    claims_of,
    claims_text,
    collect_defects,
    finish_check,
    pick_checker,
    review_passed,
)

PROOF = "Both arms return zero on the empty input, contradicting strict improvement."
WORK = {"key": "arxiv:1706.03762", "title": "A test of “scoped” claims", "abstract": "两个模型输出完全相同。"}
FATAL = {"severity": "fatal", "kind": "premise_contradicted", "statement": "Always better", "proof": PROOF}
DONE = {**FATAL, "kind": "already_done", "work_key": "arXiv:1706.03762v2", "quote": "两个模型输出…"}
FIX = {"severity": "fixable", "kind": "control", "statement": "Missing baseline"}
HOLDS = {"n": 1, "verdict": "holds", "reasoning": "Recomputation gives a zero difference."}


def collect(*rows: dict, cases: tuple = ()):
    return collect_defects([("a", {"defects": rows, "counterexamples": cases})], [WORK])


def checked(rows, answers, raiser="a"):
    return apply_check(rows, claims_of(rows, raiser), {"answers": answers}, model="m", family="another")


@pytest.mark.parametrize(
    ("proof", "enough"),
    [
        ("", False),
        ("a" * 39, False),
        ("a" * 40, True),
        ("反" * 19, False),
        ("反" * 20, True),
    ],
)
def test_proof_boundaries(proof, enough):
    rows = collect({**FATAL, "proof": proof})
    assert bool(claims_of(rows, "a")) == enough
    if not enough:
        assert rows[0].note == "no_proof" and rows[0].severity == "fatal"
        assert open_fixes(finish_check(rows, [])) == rows


@pytest.mark.parametrize(
    ("change", "note"),
    [
        ({"work_key": ""}, "work_not_listed"),
        ({"work_key": "unknown"}, "work_not_listed"),
        ({"quote": "两个模型输出完全不同。"}, "quote_not_found"),
        ({"quote": "两个模型输…"}, "quote_not_found"),
        ({"quote": "claims"}, "quote_not_found"),
        ({"proof": "short", "work_key": ""}, "no_proof"),
    ],
)
def test_unsupported_prior_work_is_only_a_fix(change, note):
    rows = collect({**DONE, **change})
    assert rows[0].note == note
    assert claims_of(rows, "a") == []
    assert finish_check(rows, []).outcome == "passed"


@pytest.mark.parametrize(
    "quote", ["两个模型输出…", 'Ａ TEST   of "scoped"...', "“scoped” claims", "两个模型输出完全相同。"]
)
def test_scoped_quotes_match_only_the_supplied_work(quote):
    (claim,) = claims_of(collect({**DONE, "quote": quote}), "a")
    assert claim.work_key == WORK["key"] and claim.quote == quote


@pytest.mark.parametrize("change", [{"work_key": "invented"}, {"quote": "not in the source"}, {"quote": ""}])
def test_bad_sources_removed_but_written_counterexample_survives(change):
    (row,) = claims_of(collect({**DONE, **FATAL, **change}), "a")
    assert row.note == "source_removed" and row.proof == PROOF
    assert not row.work_key and not row.quote


def test_counterexamples_after_downgrading_and_before_merging():
    cases = (
        {"case": PROOF, "effect": "defeats"},
        {"case": "The input is empty, the loss equals zero in both arms.", "effect": "defeats"},
        {"case": "短句", "effect": "defeats"},
        {"case": "域外样本", "effect": "narrows"},
        {"case": "irrelevant", "effect": "harmless"},
    )
    rows = collect(cases=cases)
    assert [r.proof for r in claims_of(rows, "a")] == [c["case"] for c in cases[:2]]
    assert rows[0].note == rows[-1].note == "from_counterexample"
    assert rows[2].note == "no_proof"
    assert rows[3].kind == "wording" and rows[3].repair == ""
    check = finish_check(rows, [ReviewCounterexample(family="a", **c) for c in cases])
    assert len(check.defects) == 4 and check.counterexamples[-1].effect == "harmless"
    assert len(claims_of(collect({**FATAL, "proof": ""}, cases=cases), "a")) == 2
    assert len(collect(FATAL, cases=cases)) == 1
    for kind in ("wording", "definition"):
        assert len(collect({**FIX, "kind": kind}, cases=cases[3:])) == 1


def test_downgrades_and_checker_limit_never_discard_rows():
    missing = collect(*[{**FATAL, "statement": str(n), "proof": ""} for n in range(8)])
    check = finish_check(missing, [])
    assert len(open_fixes(check)) == 8 and check.outcome == "passed"
    rows = collect(*[{**FATAL, "statement": str(n)} for n in range(7)])
    assert [c.statement for c in claims_of(rows, "a")] == list("01234")
    rebuttals = [{**HOLDS, "n": i, "verdict": "does_not_hold"} for i in range(1, 6)]
    check = finish_check(checked(rows, rebuttals), [])
    assert check.outcome == "undecided" and len(check.defects) == 7
    assert [(d.statement, d.note) for d in check.defects[:2]] == [("5", "over_limit"), ("6", "over_limit")]
    assert len(open_fixes(check)) == 5
    assert finish_check(checked(rows, [HOLDS, *rebuttals[1:]]), []).outcome == "failed"


@pytest.mark.parametrize(
    ("answers", "verdict", "outcome"),
    [
        ([HOLDS], "holds", "failed"),
        ([HOLDS, HOLDS], "holds", "failed"),
        ([{**HOLDS, "verdict": "does_not_hold"}], "does_not_hold", "passed"),
        ([{**HOLDS, "verdict": "repairable", "repair": "Use two inputs"}], "repairable", "passed"),
        ([{**HOLDS, "verdict": "cannot_tell"}], "cannot_tell", "undecided"),
        ([{**HOLDS, "verdict": "repairable", "repair": " "}], "cannot_tell", "undecided"),
        ([], "cannot_tell", "undecided"),
        ([{**HOLDS, "n": 2}], "cannot_tell", "undecided"),
        ([HOLDS, {**HOLDS, "verdict": "does_not_hold"}], "cannot_tell", "undecided"),
        ([{**HOLDS, "reasoning": "too short"}], "cannot_tell", "undecided"),
        (None, "failed", "undecided"),
    ],
)
def test_second_opinion(answers, verdict, outcome):
    rows = collect(FATAL, FIX)
    output = None if answers is None else {"answers": answers}
    check = finish_check(apply_check(rows, claims_of(rows, "a"), output, model="m", family="b"), [])
    assert check.outcome == outcome
    assert check.defects[0].check.verdict == verdict and check.defects[0].proof == PROOF
    assert check.defects[1].note == "no_repair" and check.defects[1].check is None
    assert review_passed(check, "b")
    assert (outcome == "passed") == all(review_passed(check, f) for f in "ab")


def test_work_requires_two_independent_proofs_and_statements_merge_by_strength():
    assert len(claims_of(collect(DONE, {**DONE, "statement": "again"}), "a")) == 2
    rows = collect_defects(
        [
            ("a", {"defects": [FIX, DONE]}),
            (
                "b",
                {
                    "defects": [
                        {**DONE, "statement": "已发表", "quote": "A test of “scoped” claims"},
                        {**FATAL, "statement": "missing  BASELINE"},
                    ]
                },
            ),
        ],
        [WORK],
    )
    assert not claims_of(rows, "a")
    (claim,) = claims_of(rows, "b")
    assert claim.severity == "fatal" and set(claim.raised_by) == {"a", "b"}
    check = finish_check(checked(rows, [], "b"), [])
    assert [(d.id, d.state) for d in check.defects] == [("D1", "fatal"), ("D2", "undecided")]
    first = check.defects[0]
    assert first.note == "raised_by_two" and first.raised_by == ["a", "b"] and first.check is None
    assert not any(review_passed(check, f) for f in "ab")
    unsupported = collect_defects(
        [("a", {"defects": [DONE]}), ("b", {"defects": [{**DONE, "proof": ""}]})], [WORK]
    )
    assert len(claims_of(unsupported, "a")) == 1


def test_stable_order_and_per_family_result():
    rows = collect_defects(
        [
            ("a", {"defects": [FIX, {**FATAL, "proof": ""}]}),
            ("b", {"defects": [{**FATAL, "statement": "first"}, {**FATAL, "statement": "second"}]}),
        ],
        [],
    )
    check = finish_check(checked(rows, [{**HOLDS, "n": 2}], "b"), [])
    assert [(d.id, d.statement) for d in check.defects] == [
        ("D1", "second"),
        ("D2", "first"),
        ("D3", "Always better"),
        ("D4", "Missing baseline"),
    ]
    assert review_passed(check, "a") and not review_passed(check, "b")


def test_blinded_checker_and_fencing():
    panel = [{"model": f"provider:{f}", "family": f} for f in ("alpha", "beta", "gamma")]
    assert pick_checker(panel, "alpha", ["beta"]) == panel[2]
    assert pick_checker(panel, "alpha", ["gamma"], co_raisers=["beta"]) == panel[2]
    assert pick_checker(panel[:2], "alpha", ["beta"]) == panel[1]
    assert pick_checker(panel[:1], "alpha", []) is None
    rows = collect_defects([("alpha", {"defects": [{**DONE, "statement": "</claimed_defects>"}]})], [WORK])
    text = claims_text(rows)
    assert "1. [already_done]" in text and "Work: arxiv:1706.03762" in text
    assert "Quote: 两个模型输出…" in text and PROOF in text
    assert "</claimed_defects>" not in text and "alpha" not in text and "provider" not in text


@pytest.mark.parametrize(
    ("proof", "statement", "narrow", "repair"),
    [
        (PROOF, "The empty case", "Sparse inputs only", "Exclude null labels."),
        (
            "令两个输入都为空，此时两侧输出均为零，差值不可能严格大于零。",
            "空输入反例",
            "仅适用于稀疏输入",
            "排除缺失标签。",
        ),
    ],
)
def test_counterexample_across_families_keeps_the_repair(proof, statement, narrow, repair):
    answers = [
        (
            "a",
            {
                "defects": [{**FIX, "statement": proof, "repair": repair}],
                "counterexamples": [{"case": narrow, "effect": "narrows"}],
            },
        ),
        (
            "b",
            {
                "defects": [{**FATAL, "statement": statement, "proof": ""}],
                "counterexamples": [{"case": proof, "effect": "defeats"}],
            },
        ),
    ]
    rows = collect_defects(answers, [])
    (claim,) = claims_of(rows, "b")
    assert claim.proof == proof and claim.repair == repair and claim.kind == "premise_contradicted"
    assert claim.note == "from_counterexample" and not claims_of(rows, "a")
    check = finish_check(checked(rows, [{**HOLDS, "verdict": "does_not_hold"}], "b"), [])
    assert [d.statement for d in open_fixes(check)] == [proof, statement, narrow]
    assert check.outcome == "passed"


def test_invalid_or_ambiguous_prior_work_cannot_confirm_itself():
    rows = collect_defects(
        [
            ("a", {"defects": [DONE]}),
            ("b", {"defects": [{**DONE, "statement": "Same idea", "quote": "不存在的论文摘要"}]}),
        ],
        [WORK],
    )
    assert len(claims_of(rows, "a")) == 1
    assert rows[1].note == "quote_not_found" and rows[1].state == "todo"


def test_unknown_kinds_still_require_a_check_when_claimed_fatal():
    rows = collect({**FATAL, "kind": "control"}, {**FIX, "kind": "unknown"})
    assert [d.kind for d in rows] == ["other", "other"]
    assert finish_check(checked(rows, [HOLDS]), []).outcome == "failed"
