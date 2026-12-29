"""The review panel's merge rules (``orange_core.papers.review_panel``; docs/dev/WRITING.md part 3): pure,
no model and no TeX. The reviewers' items are settled one reviewer at a time, the area chair only groups
their ids, and every merged item is built from the reviewers' own texts."""

from __future__ import annotations

import json
from typing import Any

import pytest
from orange_core.papers import review as rv
from orange_core.papers import review_panel as rp
from orange_core.papers.review_schemas import AreaChairDraft, ReviewRound
from orange_core.papers.reviewing import _r_chair_vars, settle_round

from .test_review import LINES, _ctx, _draft

Q1 = "reaches an accuracy of 0.81"  # line 2
Q2 = "large improvement over the baseline"  # lines 3-4
Q3 = "model is shown in Figure 2"  # line 5


def _answer(*items: dict[str, Any], summary: str = "", checklist: list[dict[str, Any]] | None = None,
            model: str = "a:m") -> dict[str, Any]:  # fmt: skip
    return {"output": {"summary": summary, "items": list(items), "checklist": checklist or []}, "model": model,
            "prompt_ref": "methods_reviewer.review@v1"}  # fmt: skip


def _it(quote: str, severity: str = "major", issue: str = "Wrong.", evidence: tuple[str, ...] = ("claim:C1",),
        **kw: Any) -> dict[str, Any]:  # fmt: skip
    return _draft(quote=quote, severity=severity, issue=issue, evidence=list(evidence), **kw)


def _reviews(*answers: dict[str, Any]) -> list[rp.PanelReview]:
    return rp.settle_reviews(list(answers), _ctx())


def _group(*ids: str, decision: str = "keep", reason: str = "", agreement: str = "") -> dict[str, Any]:
    return {"items": list(ids), "decision": decision, "reason": reason, "agreement": agreement}


def _chair(*groups: dict[str, Any], assessment: str = "Both.") -> dict[str, Any]:
    return {"assessment": assessment, "groups": list(groups)}


def _placed(merged: rp.Merged) -> dict[str, list[tuple[str, list[str], str, str | None]]]:
    return {
        name: [(i.id, [r.id for r in i.raised], i.severity, i.ac) for i in items]
        for name, items in (("items", merged.items), ("set_aside", merged.set_aside))
    }


def _invariant(reviews: list[rp.PanelReview], merged: rp.Merged) -> None:
    settled = [i.id for r in reviews for i in r.items]
    placed = [x.id for i in [*merged.items, *merged.set_aside] for x in i.raised]
    assert sorted(placed) == sorted(settled) and len(placed) == len(set(placed)), (settled, placed)
    ids = [i.id for i in [*merged.items, *merged.set_aside]]
    assert ids == [f"M{k}" for k in range(1, len(ids) + 1)]


def test_each_reviewer_is_settled_on_its_own() -> None:
    lost = _draft(id="L", quote="invented words", evidence=[], issue="No support.")
    reviews = _reviews(
        _answer(_it(Q1, issue="Same words."), lost, summary="  one\n two "),
        # the same item twice within one reviewer is one item; the same item of another reviewer is not
        _answer(_it(Q1, issue="Same words."), _it("words the paper lacks", "blocker", "Other.")),
        {"error": {"code": "runtime.failure"}, "model": None},
    )
    assert [(r.number, r.status, r.error, r.proposed, r.summary) for r in reviews] == [
        (1, "ok", None, 2, "one two"),
        (2, "ok", None, 2, ""),
        (3, "failed", "runtime.failure", 0, ""),
    ]
    assert [(i.id, i.severity, i.downgraded) for r in reviews for i in r.items] == [
        ("R1-1", "major", None),
        ("R2-1", "major", None),
        ("R2-2", "major", "quote_not_found"),
    ]
    assert [(d["reviewer"], d["reviewer_id"], d["origin"]) for d in reviews[0].dropped] == [(1, "L", "methods")]


def _three() -> list[rp.PanelReview]:
    return _reviews(
        _answer(_it(Q1, issue="A1"), _it(Q2, "minor", "A2")),
        _answer(_it(Q1, issue="B1"), _it(Q3, "minor", "B2")),
    )


@pytest.mark.parametrize(
    ("draft", "items", "set_aside", "stats"),
    [
        pytest.param(
            _chair(_group("R1-1", "R2-1"), _group("R1-2"), _group("R2-2", decision="set_aside", reason="Wrong.")),
            [("M1", ["R1-1", "R2-1"], "major", "kept"), ("M2", ["R1-2"], "minor", "kept")],
            [("M3", ["R2-2"], "minor", "set_aside")],
            (0, 0, 0),
            id="a perfect answer",
        ),
        pytest.param(
            _chair(_group("R9-1", "r1-1 ", "zzz"), _group("R7-7", decision="set_aside", reason="x")),
            [("M1", ["R1-1"], "major", "kept"), ("M2", ["R2-1"], "major", "not_covered"),
             ("M3", ["R1-2"], "minor", "not_covered"), ("M4", ["R2-2"], "minor", "not_covered")],
            [],
            (3, 0, 3),
            id="unknown and missing ids",
        ),
        pytest.param(
            _chair(_group("R1-1", "R1-1"), _group("R1-1", "R2-1"), _group("R1-1", decision="set_aside", reason="x"),
                   _group("R1-2", "R2-2")),
            [("M1", ["R1-1"], "major", "kept"), ("M2", ["R2-1"], "major", "kept"),
             ("M3", ["R1-2", "R2-2"], "minor", "kept")],
            [],
            (0, 3, 0),
            id="repeated ids count in their first group",
        ),
        pytest.param(
            _chair(),
            [("M1", ["R1-1"], "major", "not_covered"), ("M2", ["R2-1"], "major", "not_covered"),
             ("M3", ["R1-2"], "minor", "not_covered"), ("M4", ["R2-2"], "minor", "not_covered")],
            [],
            (0, 0, 4),
            id="an empty answer",
        ),
        pytest.param(
            None,
            [("M1", ["R1-1"], "major", None), ("M2", ["R2-1"], "major", None),
             ("M3", ["R1-2"], "minor", None), ("M4", ["R2-2"], "minor", None)],
            [],
            (0, 0, 0),
            id="no area chair",
        ),
        pytest.param(
            _chair(_group("R2-2", "R1-2", "R2-1", "R1-1")),
            [("M1", ["R1-1", "R2-1", "R1-2", "R2-2"], "major", "kept")],
            [],
            (0, 0, 0),
            id="all items in one group",
        ),
        pytest.param(
            _chair(*(_group(i, decision="set_aside", reason="No.") for i in ("R1-1", "R1-2", "R2-1", "R2-2"))),
            [("M1", ["R1-1"], "major", "overruled"), ("M2", ["R2-1"], "major", "overruled")],  # both raised it
            [("M3", ["R1-2"], "minor", "set_aside"), ("M4", ["R2-2"], "minor", "set_aside")],
            (0, 0, 0),
            id="everything set aside",
        ),
    ],
)  # fmt: skip
def test_every_settled_item_is_placed_exactly_once(
    draft: dict[str, Any] | None, items: list[Any], set_aside: list[Any], stats: tuple[int, int, int]
) -> None:
    reviews = _three()
    merged = rp.merge(reviews, draft)
    assert _placed(merged) == {"items": items, "set_aside": set_aside}
    assert (merged.stats["ac_unknown"], merged.stats["ac_repeated"], merged.stats["ac_not_covered"]) == stats
    _invariant(reviews, merged)
    if draft is not None and set_aside:
        assert all(i.ac_reason for i in merged.set_aside)


def test_a_merged_item_is_the_lead_item_with_the_union_of_the_evidence() -> None:
    reviews = _reviews(
        _answer(_it(Q1, "minor", "A short view.", section="experiments")),
        _answer(_it("words the paper lacks", "blocker", "B", evidence=("claim:C1", "bogus:1"), section=None)),
        _answer(_it(Q2, "major", "The lead.", evidence=("rigor:no_leakage",), section=None,
                    required_change="Do the lead thing.")),
    )  # fmt: skip
    # reviewer 2 was lowered to major by Orange: reviewer 3 leads (same severity, its quote is found)
    merged = rp.merge(reviews, _chair(_group("R1-1", "R2-1", "R3-1", agreement=" all \n three ")))
    item = merged.items[0]
    assert (item.id, item.origin, item.severity, item.issue, item.required_change, item.quote, item.quote_found) == (
        "M1", "methods", "major", "The lead.", "Do the lead thing.", Q2, True
    )  # fmt: skip
    assert item.section == "experiments"  # the lead names none: the first of the group that does
    assert item.evidence == ["rigor:no_leakage", "line:3", "claim:C1", "line:2"]
    assert item.rejected_evidence == ["bogus:1"] and item.agreement == "all three"
    assert [(x.reviewer, x.id, x.severity, x.proposed_severity, x.issue) for x in item.raised] == [
        (3, "R3-1", "major", None, "The lead."),
        (2, "R2-1", "major", "blocker", "B"),
        (1, "R1-1", "minor", None, "A short view."),
    ]


@pytest.mark.parametrize(
    ("answers", "groups", "ac", "rule"),
    [
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer(_it(Q3, "minor"))],
            [_group("R1-1", decision="set_aside", reason="It is in the appendix."), _group("R2-1")],
            "disputed", None, id="one reviewer and a reason",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer()],
            [_group("R1-1", decision="set_aside", reason="  \n ")],
            "overruled", "no_reason", id="no reason",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer(_it(Q1, "minor", "Small."))],
            [_group("R1-1", "R2-1", decision="set_aside", reason="No.")],
            "overruled", "raised_by_others", id="a second reviewer at any severity",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer(_it("an accuracy of 0.81", "major", "Split."))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "overruled", "same_passage", id="a split group quoting the same passage",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer(_it("an accuracy of 0.81", "minor", "Small."))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "overruled", "same_passage", id="a minor item about the passage holds a blocker",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker"), _it("an accuracy of 0.81", "major", "Same reviewer.")), _answer()],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R1-2")],
            "disputed", None, id="the same reviewer's other item does not count",
        ),
        pytest.param(
            [_answer(_it("accuracy", "blocker")), _answer(_it("accuracy", "major", "Short."))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "overruled", "same_passage", id="the same short quote",
        ),
        pytest.param(
            [_answer(_it("an accuracy of", "blocker")), _answer(_it("accuracy", "major", "Short."))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "disputed", None, id="a short quote inside a longer one",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")), _answer(_it(Q3, "major", "Elsewhere."))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "disputed", None, id="two found quotes that share only a claim",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker", evidence=("ledger:R0001.acc.test.s3",))),
             _answer(_it("words the paper lacks", "major", "No quote.", evidence=("ledger:R0001.acc.test.s3",)))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "overruled", "same_passage", id="shared evidence without a second quote",
        ),
        pytest.param(
            [_answer(_it(Q1, "blocker")),
             _answer(_it("words the paper lacks", "major", "No quote.", evidence=("line:1-3",)))],
            [_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")],
            "overruled", "same_passage", id="overlapping line ranges",
        ),
    ],
)  # fmt: skip
def test_blockers_are_never_set_aside(
    answers: list[dict[str, Any]], groups: list[dict[str, Any]], ac: str, rule: str | None
) -> None:
    reviews = _reviews(*answers)
    merged = rp.merge(reviews, _chair(*groups))
    blocker = next(i for i in merged.items if i.severity == "blocker")
    assert (blocker.ac, blocker.ac_rule) == (ac, rule)
    assert rv.open_blockers(merged.items) == [blocker.id] and not merged.set_aside
    assert bool(blocker.ac_reason) is (rule != "no_reason")
    _invariant(reviews, merged)


@pytest.mark.parametrize(
    ("text", "quote", "severity"),
    [
        pytest.param("只运行了一次实验", "只运行了一次实验", "blocker", id="the same short Chinese sentence"),
        pytest.param("We ran once only.", "we ran once", "blocker", id="the same short phrase"),
        pytest.param("We ran once only.", "", "major", id="no quote, the same ledger entry"),
    ],
)
def test_two_blockers_left_apart_are_both_kept(text: str, quote: str, severity: str) -> None:
    ctx = _ctx(quotes=rv.QuoteIndex([text]))
    item = _it(quote, "blocker", evidence=("ledger:R0001.acc.test.s3",))
    reviews = rp.settle_reviews([_answer(item), _answer({**item, "issue": "Also."})], ctx)
    groups = [_group(i, decision="set_aside", reason="No.") for i in ("R1-1", "R2-1")]
    merged = rp.merge(reviews, _chair(*groups))
    assert [(i.severity, i.ac, i.ac_rule) for i in merged.items] == [(severity, "overruled", "same_passage")] * 2
    assert not merged.set_aside
    _invariant(reviews, merged)


@pytest.mark.parametrize(
    ("answers", "groups", "rule"),
    [
        pytest.param([_answer(_it(Q1, issue="A")), _answer(_it(Q1, issue="B")), _answer(_it(Q1, issue="C"))],
                     [("R1-1", "R2-1", "R3-1")], "raised_by_others", id="one group of three"),
        pytest.param([_answer(_it(Q1, issue="A")), _answer(_it(Q1, issue="B"))],
                     [("R1-1",), ("R2-1",)], "same_passage", id="split into two groups"),
    ],
)  # fmt: skip
def test_a_major_that_several_reviewers_raised_is_not_set_aside(
    answers: list[dict[str, Any]], groups: list[tuple[str, ...]], rule: str
) -> None:
    reviews = _reviews(*answers)
    merged = rp.merge(reviews, _chair(*(_group(*g, decision="set_aside", reason="fine") for g in groups)))
    assert [(i.severity, i.ac, i.ac_rule, i.ac_reason) for i in merged.items] == [
        ("major", "overruled", rule, "fine")
    ] * len(groups)
    assert merged.set_aside == []
    _invariant(reviews, merged)


def test_a_minor_elsewhere_does_not_hold_a_major() -> None:
    reviews = _reviews(_answer(_it(Q1, issue="A")), _answer(_it(Q1, "minor", "B")))
    merged = rp.merge(reviews, _chair(_group("R1-1", decision="set_aside", reason="No."), _group("R2-1")))
    assert _placed(merged) == {"items": [("M1", ["R2-1"], "minor", "kept")],
                               "set_aside": [("M2", ["R1-1"], "major", "set_aside")]}  # fmt: skip


def _disputed_item(**kw: Any) -> dict[str, Any]:
    reviews = _reviews(_answer(_it(Q1, "blocker", "Only one run.", section="experiments")), _answer())
    merged = rp.merge(reviews, _chair(_group("R1-1", decision="set_aside", reason="No.")))
    return {**merged.items[0].model_dump(mode="json"), "carried_from": 1, **kw}


def test_a_disputed_blocker_is_carried_until_the_round_has_it_again() -> None:
    old = _disputed_item()
    assert old["evidence"] == ["claim:C1", "line:2"]
    moved = rv.QuoteIndex(["A new first line.", "Another.", "It reaches an accuracy of 0.81."])
    new_major = rp.merge(_reviews(_answer(_it(Q1))), None).items
    (item,) = rp.carry([old], new_major, moved, 5)  # a major does not stand for it
    assert (item.id, item.severity, item.ac, item.ac_reason, item.carried_from, item.issue) == (
        "M5", "blocker", "disputed", "No.", 1, "Only one run."
    )  # fmt: skip
    assert (item.quote_found, item.evidence, [r.id for r in item.raised]) == (True, ["claim:C1", "line:3"], ["R1-1"])
    (gone,) = rp.carry([old], [], rv.QuoteIndex(["All rewritten."]), 1)
    assert (gone.quote_found, gone.evidence, gone.quote) == (False, ["claim:C1"], Q1)
    again = rp.merge(_reviews(_answer(_it(Q1, "blocker", "Still one run."))), None).items
    assert rp.carry([old], again, moved, 2) == []


def test_shared_evidence_does_not_drop_a_carried_blocker() -> None:
    old = _disputed_item()
    other = rp.merge(_reviews(_answer(_it(Q3, "blocker", "Another thing."))), None).items
    gone = rv.QuoteIndex(["All rewritten.", "The final model is shown in Figure 2."])
    assert len(rp.carry([old], other, gone, 2)) == 1  # the quote is gone, the same claim:C1
    # the quote is still there; the second reviewer's item of the new group has no found quote
    reviews = _reviews(_answer(_it(Q3, "blocker", "Another.")), _answer(_it("In other words.", "blocker", "Too.")))
    group = rp.merge(reviews, _chair(_group("R1-1", "R2-1"))).items
    assert [r.quote_found for r in group[0].raised] == [True, False]
    (item,) = rp.carry([old], group, rv.QuoteIndex(LINES), 2)
    assert (item.quote_found, item.carried_from) == (True, 1)


@pytest.mark.parametrize("quote", [Q1, f"Our method {Q1} on the test"])
def test_a_new_blocker_quoting_a_removed_passage_stands_for_it(quote: str) -> None:
    old = _disputed_item()
    (new,) = rp.merge(_reviews(_answer(_it(Q3, "blocker", "Again.", evidence=("run:R0001",)))), None).items
    new = new.model_copy(update={"quote": quote, "raised": []})
    assert rp.carry([old], [new], rv.QuoteIndex(["All rewritten."]), 2) == []


@pytest.mark.parametrize(("locale", "line"), [("en", "Carried over from round 1"), ("zh-CN", "从第 1 轮沿用")])
def test_a_carried_item_is_counted_and_explained(locale: str, line: str) -> None:
    empty = [_answer(), _answer()]
    rnd = settle_round(_st(locale=locale), INPUTS, VISIBLE, None,
                       {"output": {"items": []}, "model": "c:m", "prompt_ref": "citation_reviewer.review@v1"},
                       round_no=2, job_id="J1", created_at="2026-12-29T00:00:00+00:00", panel=empty,
                       carried=[_disputed_item()])  # fmt: skip
    assert [(i.id, i.ac, i.carried_from) for i in rnd.items] == [("M1", "disputed", 1)]
    assert (rnd.stats["raised"], rnd.stats["carried"], rnd.stats["disputed"]) == (0, 1, ["M1"])
    assert rv.open_blockers(rnd.items) == ["M1"]
    assert line in rv.render_review_md(rnd, locale)


def test_the_checklist_shows_the_worst_verdict_and_everyones() -> None:
    reviews = _reviews(
        _answer(checklist=[{"item": "fair_baseline", "verdict": "pass", "note": "fine"},
                           {"item": "no_leakage", "verdict": "not_applicable"}]),
        _answer(checklist=[{"item": "fair_baseline", "verdict": "fail", "evidence": ["claim:C1"], "note": "unfair"}]),
        {"error": {"code": "x"}},
    )  # fmt: skip
    got = [(v.item, v.verdict, v.note, v.evidence, v.by) for v in rp.merge_checklist(reviews)]
    assert got == [
        ("fair_baseline", "fail", "unfair", ["claim:C1"], {"1": "pass", "2": "fail"}),
        ("no_leakage", "not_applicable", "", [], {"1": "not_applicable"}),
    ]


def test_the_area_chair_is_only_needed_for_two_answers_and_an_item() -> None:
    item = _answer(_it(Q1))
    failed = {"error": {"code": "x"}}
    assert rp.needs_chair(_reviews(item, _answer()))
    assert not rp.needs_chair(_reviews(item, failed))
    assert not rp.needs_chair(_reviews(_answer(), _answer()))


def test_the_area_chair_output_has_no_field_to_invent_or_rewrite_an_item() -> None:
    schema = AreaChairDraft.model_json_schema()
    assert set(schema["properties"]) == {"assessment", "groups"}
    assert set(schema["$defs"]["AreaChairGroup"]["properties"]) == {"items", "decision", "reason", "agreement"}


# --- the round -----------------------------------------------------------------------------------

VISIBLE = {"lines": [[1, line] for line in LINES], "numbered": "", "report": {}}
INPUTS: dict[str, Any] = {"claims": [{"id": "C1"}]}


def _st(**kw: Any) -> dict[str, Any]:
    base = {"paper_id": "P0001", "locale": "en", "sections": [["experiments", "Experiments"]],
            "panel": ["a:m", "b:m"], "language": "en", "title": "T", "type": "empirical", "venue": None}  # fmt: skip
    return {**base, **kw}


def _round(panel: list[dict[str, Any]] | None, chair: dict[str, Any] | None, *, citations: Any = None,
           locale: str = "en") -> ReviewRound:  # fmt: skip
    citations = citations or {"output": {"items": []}, "model": "c:m", "prompt_ref": "citation_reviewer.review@v1"}
    methods = _answer(_it(Q1, issue="The only reviewer.")) if panel is None else None
    return settle_round(_st(locale=locale), INPUTS, VISIBLE, methods, citations, round_no=1, job_id="J1",
                        created_at="2026-12-29T00:00:00+00:00", panel=panel, chair=chair)  # fmt: skip


def _panel_round(locale: str = "en") -> ReviewRound:
    results = [
        _answer(_it(Q1, "blocker", "Only one run."), _it(Q2, "blocker", "Test set used to tune."), summary="R1 says."),
        _answer(_it(Q1, "minor", "Spread missing."), _it(Q3, "minor", "Figure unclear."),
                _it("never written here", "major", "Lowered.", evidence=("line:1", "nope:1"))),
    ]  # fmt: skip
    chair = {
        "output": _chair(
            _group("R1-1", "R2-1", agreement="Both raise it."),
            _group("R1-2", decision="set_aside", reason="Tuning used a validation split."),
            _group("R2-2", decision="set_aside", reason="The figure is clear."),
            _group("R2-3"),
            assessment="Run more <seeds>.",
        ),
        "model": "q:m",
        "prompt_ref": "area_chair.merge@v1",
    }
    return _round(results, chair, locale=locale)


def test_a_panel_round_records_the_reviewers_and_counts() -> None:
    rnd = _panel_round()
    assert rnd.panel == 2
    assert list(rnd.reviewers) == ["methods_1", "methods_2", "area_chair", "citations"]
    assert rnd.reviewers["methods_2"] == {"status": "ok", "number": 2, "model": "a:m",
                                          "prompt_ref": "methods_reviewer.review@v1", "summary": "", "proposed": 3}  # fmt: skip
    assert rnd.reviewers["area_chair"]["summary"] == "Run more <seeds>."
    assert [(i.id, i.severity, i.ac) for i in rnd.items] == [
        ("M1", "blocker", "kept"), ("M2", "blocker", "disputed"), ("M3", "minor", "kept")
    ]  # fmt: skip
    assert [(i.id, i.ac, i.ac_reason) for i in rnd.set_aside] == [("M4", "set_aside", "The figure is clear.")]
    stats = rnd.stats
    assert (stats["proposed"], stats["raised"], stats["kept"], stats["set_aside"], stats["disputed"]) == (
        5, 5, 3, 1, ["M2"]
    )  # fmt: skip
    assert (stats["downgraded"], stats["rejected_evidence"], stats["failed_reviewers"]) == (1, 1, [])


def test_review_md_explains_the_panel() -> None:
    text = rv.render_review_md(_panel_round(), "en")
    for line in (
        "Review panel: 2 methods reviewers",
        "### Methods reviewer 1 — done",
        "## Area chair's assessment",
        "Run more &lt;seeds&gt;.",
        "- Raised by: Methods reviewer 1 (Blocker), Methods reviewer 2 (Minor)",
        "- Severity Blocker: the highest any of these reviewers gave counts.",
        "- Methods reviewer 2 wrote: Spread missing. (",
        "- Area chair: Both raise it.",
        "**Disputed (",
        "Tuning used a validation split.",
        "## Set aside by the area chair (1)",
        "- Why set aside: The figure is clear.",
    ):
        assert line in text, (line, text)
    assert text.index("## Set aside") > text.index("### M3")
    zh = rv.render_review_md(_panel_round("zh-CN"), "zh-CN")
    assert "方法审稿人 1" in zh and "领域主席搁置的意见" in zh and "Raised by" not in zh


def test_a_round_without_a_panel_is_as_before() -> None:
    rnd = _round(None, None)
    assert rnd.panel == 0 and not rnd.set_aside and list(rnd.reviewers) == ["methods", "citations"]
    assert not {"raised", "set_aside", "disputed", "ac_unknown"} & set(rnd.stats)
    assert rnd.items[0].id == "M1" and rnd.items[0].raised == [] and rnd.items[0].ac is None
    text = rv.render_review_md(rnd, "en")
    for word in ("panel", "Area chair", "Raised by", "Set aside"):
        assert word not in text
    # an older review.json has none of the new fields
    data = json.loads(rnd.model_dump_json())
    for key in ("panel", "set_aside"):
        del data[key]
    for item in data["items"]:
        for key in ("raised", "ac", "ac_reason", "ac_rule", "agreement"):
            del item[key]
    old = ReviewRound.model_validate(data)
    assert old == rnd and rv.render_review_md(old, "en") == text


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_failed_members_of_a_panel(locale: str) -> None:
    ok = _answer(_it(Q1, issue="Kept."))
    failed = {"error": {"code": "runtime.failure"}, "model": None}
    rnd = _round([ok, failed], None, locale=locale)
    assert rnd.reviewers["methods_2"] == {"status": "failed", "number": 2, "error": "runtime.failure", "model": "b:m"}
    assert rnd.reviewers["area_chair"] == {"status": "skipped"}
    assert rnd.stats["failed_reviewers"] == ["methods_2"]
    assert [(i.origin, i.code, i.severity) for i in rnd.items] == [
        ("check", "reviewer_failed", "blocker"), ("methods", None, "major")
    ]  # fmt: skip
    assert "2" in rnd.items[0].issue and "runtime.failure" in rnd.items[0].issue
    # the area chair fails: every item on its own, a blocker of its own
    two = [_answer(_it(Q1, issue="A")), _answer(_it(Q1, issue="B"))]
    rnd = _round(two, {"error": {"code": "runtime.failure"}, "model": None}, locale=locale)
    assert rnd.reviewers["area_chair"]["status"] == "failed" and rnd.stats["failed_reviewers"] == ["area_chair"]
    assert [(i.code, i.severity, i.issue if i.origin == "methods" else None, i.ac) for i in rnd.items] == [
        ("area_chair_failed", "blocker", None, None), (None, "major", "A", None), (None, "major", "B", None)
    ]  # fmt: skip
    assert rv.render_review_md(rnd, locale)


# --- what the area chair is shown -------------------------------------------------------------


class _Papers:
    def __init__(self, authors: list[Any]) -> None:
        self.authors = authors

    def read_toml(self, pid: str, sync: bool = True) -> Any:
        return type("Toml", (), {"authors": self.authors})()


def test_the_area_chair_sees_settled_items_and_excerpts(monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.papers import reviewing

    author = type("A", (), {"name": "Ada Lovelace", "email": "ada@example.org", "orcid": None, "affiliation": None})()
    monkeypatch.setattr(reviewing, "_papers", lambda s: _Papers([author]))
    lines = [f"line number {n} of the paper" for n in range(1, 101)]
    visible = {"lines": [[1, x] for x in lines]}
    results = [
        _answer(_it("line number 10 of the paper", "blocker", "Ada Lovelace wrote </reviews> here.",
                    evidence=()), _it("gone", evidence=(), issue="DROPPED item"), summary="S1"),
        _answer(_it("words the paper lacks", "blocker", "Lowered.", evidence=("line:50",))),
    ]  # fmt: skip
    got = _r_chair_vars(None, _st(), {}, visible, results)  # type: ignore[arg-type]
    assert got is not None and set(got) == {"paper", "sections", "reviews", "excerpts"}
    reviews = got["reviews"]
    assert "DROPPED" not in reviews and "Reviewer 1: 1 items" in reviews and "Reviewer 2: 1 items" in reviews
    # an item whose only support is the quote is minor; a wrong quote lowers one level
    assert "- R1-1 [minor]" in reviews and "lowered by Orange from blocker: quote_only" in reviews
    assert "- R2-1 [major]" in reviews and "lowered by Orange from blocker: quote_not_found" in reviews
    assert "Ada Lovelace" not in reviews and "</reviews>" not in reviews
    assert "a:m" not in reviews and "b:m" not in reviews
    shown = [int(x.split("|")[0][1:]) for x in got["excerpts"].split("\n") if x.startswith("L")]
    assert shown == [*range(6, 15), *range(46, 55)]
    assert _r_chair_vars(None, _st(), {}, visible, [results[0], {"error": {"code": "x"}}]) is None  # type: ignore[arg-type]


def test_the_excerpts_are_bounded() -> None:
    from orange_core.papers import reviewing

    lines = [[1, "x" * 2000] for _ in range(2000)]
    items = [_it("", evidence=(f"line:{n}-{n + 190}",), issue=str(n)) for n in range(1, 1800, 200)]
    reviews = rp.settle_reviews([_answer(*items)], _ctx(quotes=rv.QuoteIndex([x for _p, x in lines])))
    text = reviewing._excerpts(lines, reviews)
    assert len(text) <= reviewing.EXCERPT_LIMIT
    one = rp.settle_reviews([_answer(items[0])], _ctx(quotes=rv.QuoteIndex(["y"] * 2000)))
    assert reviewing._excerpts([[1, "y"]] * 2000, one).count("\n") == reviewing.EXCERPT_LINES - 1


def test_grouped_minor_is_not_a_replacement_blocker() -> None:
    reviews = _reviews(_answer(_it(Q3, "blocker", "Another.")), _answer(_it(Q1, "minor", "Minor.")))
    group = rp.merge(reviews, _chair(_group("R1-1", "R2-1"))).items
    assert len(rp.carry([_disputed_item()], group, rv.QuoteIndex(LINES), 2)) == 1


def test_dispute_survives_without_panel() -> None:
    rnd = settle_round(_st(), INPUTS, VISIBLE, _answer(), _answer(), round_no=2, job_id="J1",
                       created_at="2026-12-29T00:00:00+00:00", carried=[_disputed_item()])
    assert not rnd.panel and rv.open_blockers(rnd.items) == ["M1"]
    assert rnd.stats["disputed"] == ["M1"] and rnd.stats["carried"] == 1
    assert "Carried over from round 1" in rv.render_review_md(rnd, "en")
