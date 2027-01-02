"""The deterministic part of the review stage (``orange_core.papers.review``; docs/dev/WRITING.md part 3):
evidence and quotes decide what a reviewer's item is worth, Orange's own checks, the rigor checklist,
the response mapping, and the submittable rules (review gates, acceptance, waiver, round cap)."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor, NewEvent
from orange_core.papers import PaperService
from orange_core.papers import review as rv
from orange_core.papers.errors import ReviewItemNotFound, ReviewNothingToAccept
from orange_core.papers.review_schemas import ReviewItem, ReviewRound
from orange_core.papers.states import InvalidPaperTransition
from orange_core.workspace import Workspace

LINES = [
    "1 Introduction",
    "Our method reaches an accuracy of 0.81 on the test",
    "split, a large improve-",
    "ment over the baseline [1].",
    "The ﬁnal model is shown in Figure 2.",
]


def _ctx(**kw: Any) -> rv.EvidenceContext:
    base: dict[str, Any] = {
        "sections": ["introduction", "experiments"],
        "value_keys": {"R0001.acc.test.s3"},
        "runs": {"R0001"},
        "citekeys": {"lovelace2024good"},
        "claims": {"C1"},
        "rigor": {"fair_baseline", "no_leakage"},
        "quotes": rv.QuoteIndex(LINES),
    }
    base.update(kw)
    return rv.EvidenceContext(**base)


def _draft(**kw: Any) -> dict[str, Any]:
    base = {"id": "X1", "severity": "blocker", "section": "experiments", "quote": "", "issue": "Wrong.",
            "evidence": [], "required_change": "Fix it."}  # fmt: skip
    base.update(kw)
    return base


def test_references_resolve_only_to_what_the_round_offers() -> None:
    ctx = _ctx()
    assert rv.resolve_ref("ledger:R0001.acc.test.s3", ctx) == "ledger:R0001.acc.test.s3"
    assert rv.resolve_ref("\\ov{R0001.acc.test.s3}", ctx) == "ledger:R0001.acc.test.s3"
    assert rv.resolve_ref("[@lovelace2024good]", ctx) == "cite:lovelace2024good"
    assert rv.resolve_ref("cite:@lovelace2024good", ctx) == "cite:lovelace2024good"
    assert rv.resolve_ref("run:r0001", ctx) == "run:R0001"
    assert rv.resolve_ref("claim:c1", ctx) == "claim:C1"
    assert rv.resolve_ref("rigor:no_leakage", ctx) == "rigor:no_leakage"
    assert rv.resolve_ref("L2", ctx) == "line:2"
    assert rv.resolve_ref("lines 2-4", ctx) == "line:2-4"
    assert rv.resolve_ref("line:3–5", ctx) == "line:3-5"
    for bad in ("ledger:R0009.acc", "cite:vaswani2017attention", "run:R0002", "claim:C9", "rigor:made_up",
                "line:0", "line:6", "line:4-2", "Table 3", "the abstract", "src:sections/x.tex:3"):  # fmt: skip
        assert rv.resolve_ref(bad, ctx) is None, bad


def test_quotes_are_found_across_lines_hyphens_ligatures_and_case() -> None:
    q = rv.QuoteIndex(LINES)
    assert q.find("accuracy of 0.81 on the test split") == 2
    assert q.find("A LARGE IMPROVEMENT over the baseline") == 3
    assert q.find("The final model is shown") == 5
    assert q.find("“Our method reaches”") == 2
    assert q.find("an accuracy of 0.95") is None
    assert q.find("model") is None  # too short to prove anything


def test_items_are_kept_lowered_or_dropped_by_their_evidence() -> None:
    items, dropped = rv.settle_items(
        "methods",
        [
            # resolvable evidence and a quote of the text: kept as proposed, the line is added
            _draft(id="M7", quote="an accuracy of 0.81 on the test", evidence=["ledger:R0001.acc.test.s3"]),
            # resolvable evidence, but the quote is not in the paper: one level lower
            _draft(id="M8", quote="an accuracy of 0.95", evidence=["run:R0001"]),
            # only a quote (its evidence does not resolve): minor
            _draft(id="M9", severity="major", quote="a large improvement over the baseline", evidence=["Table 9"],
                   issue="The improvement is not significant."),
            # neither: dropped
            _draft(id="M10", quote="a sentence nobody wrote", evidence=["ledger:R0042.f1"], issue="Invented."),
            # the same item twice: once
            _draft(id="M11", quote="an accuracy of 0.81 on the test", evidence=["ledger:R0001.acc.test.s3"]),
            # an unknown section is no section
            _draft(id="M12", section="results", severity="minor", evidence=["line:1"], issue="Heading."),
        ],
        _ctx(),
    )  # fmt: skip
    by_reviewer = {i.reviewer_id: i for i in items}
    assert [i.id for i in items] == ["M1", "M2", "M3", "M4"]
    kept = by_reviewer["M7"]
    assert kept.severity == "blocker" and kept.downgraded is None and kept.quote_found
    assert kept.evidence == ["ledger:R0001.acc.test.s3", "line:2"]
    lowered = by_reviewer["M8"]
    assert (lowered.severity, lowered.proposed_severity, lowered.downgraded) == ("major", "blocker", "quote_not_found")
    quote_only = by_reviewer["M9"]
    assert (quote_only.severity, quote_only.downgraded) == ("minor", "quote_only")
    assert quote_only.evidence == ["line:3"] and quote_only.rejected_evidence == ["Table 9"]
    assert by_reviewer["M12"].section is None and by_reviewer["M12"].severity == "minor"
    assert [d["reviewer_id"] for d in dropped] == ["M10"] and dropped[0]["reason"] == "no_evidence"
    assert rv.open_blockers(items) == ["M1"]


def test_the_rigor_checklist_needs_evidence_for_a_fail() -> None:
    verdicts = rv.settle_checklist(
        [
            {"item": "fair_baseline", "verdict": "fail", "evidence": ["Table 2"], "note": "untuned"},
            {"item": "no_leakage", "verdict": "fail", "evidence": ["line:2"], "note": "test used for tuning"},
            {"item": "made_up_item", "verdict": "pass"},
        ],
        _ctx(),
    )
    by_item = {v.item: v for v in verdicts}
    assert set(by_item) == {"fair_baseline", "no_leakage"}
    assert by_item["fair_baseline"].verdict == "unclear" and by_item["fair_baseline"].downgraded
    assert by_item["no_leakage"].verdict == "fail" and by_item["no_leakage"].evidence == ["line:2"]


def test_responses_map_every_item_and_cannot_claim_a_change_that_did_not_happen() -> None:
    items = [
        ReviewItem(id="M1", origin="methods", severity="major", issue="i", required_change="c"),
        ReviewItem(id="C1", origin="citations", severity="minor", issue="i", required_change="c"),
    ]
    given = [
        {"item_id": "m1", "action": "changed", "change": "Reported the spread."},
        {"item_id": "M9", "action": "changed", "change": "Not an item of this section."},
    ]
    mapped = rv.settle_responses(items, given, changed=True)
    assert mapped == [
        {"item_id": "M1", "action": "changed", "change": "Reported the spread.", "reason": ""},
        {"item_id": "C1", "action": "not_addressed", "change": "", "reason": ""},
    ]
    unchanged = rv.settle_responses(items, given, changed=False)
    assert unchanged[0]["action"] == "not_addressed"
    declined = rv.settle_responses(items, [{"item_id": "C1", "action": "declined", "reason": "misread"}], changed=False)
    assert declined[1]["action"] == "declined" and declined[1]["reason"] == "misread"


def test_orange_checks_flag_hidden_text_citations_numbers_and_the_disclosure() -> None:
    inputs = {
        "hidden": {"pieces": {"low_contrast": 2, "render_mode": 1}, "characters": {"format": 3}, "pages_affected": [2]},
        "citekeys": ["a", "b"],
        "citation_findings": [
            {"code": "retraction_unknown", "file": "papers/W1/sections/intro.tex", "line": 4, "citekey": "a",
             "section": "intro"},
            {"code": "todo", "file": "papers/W1/sections/related.tex", "line": 9, "citekey": None, "section": "related"},
        ],
        "build": {"undefined_citations": 0, "undefined_references": 2},
        "lint": {"findings": [{"file": "papers/W1/sections/x.tex", "line": 3}], "raw": [
            {"file": "papers/W1/sections/x.tex", "line": 5, "text": "0.5", "section": "x"}]},
        "runs": [{"id": "R0001", "provenance": "partial", "missing_provenance": ["hardware"]},
                 {"id": "R0002", "provenance": "complete"}],
        "disclosure": {"expected_in_pdf": True, "visible": False},
    }  # fmt: skip
    found = {i.code: i for i in rv.check_items(inputs, language="en")}
    assert found["hidden_text"].severity == "blocker" and "2" in found["hidden_text"].issue
    assert found["invisible_characters"].severity == "minor"
    assert found["retraction_unknown"].evidence == ["src:papers/W1/sections/intro.tex:4", "cite:a"]
    assert found["todo_left"].severity == "major" and found["todo_left"].section == "related"
    assert found["undefined_references"].severity == "major"
    assert found["unsourced_numbers"].args["count"] == 1
    assert found["raw_number"].args["number"] == "0.5"
    assert found["run_provenance_partial"].evidence == ["run:R0001"]
    assert found["disclosure_not_visible"].severity == "blocker"
    assert all(i.origin == "check" and i.id.startswith("K") for i in found.values())
    zh = {i.code: i for i in rv.check_items(inputs, language="zh-CN")}
    assert "隐藏文字" in zh["hidden_text"].issue


@pytest.mark.parametrize(("locale", "label"), [("en", "pre-submission self-check"), ("zh-CN", "投稿前自查")])
def test_every_review_file_is_labelled_a_self_check(locale: str, label: str) -> None:
    rnd = ReviewRound(paper_id="W0001", round=1, items=[
        ReviewItem(id="M1", origin="methods", severity="blocker", issue="Leak.", required_change="Fix.",
                   quote="the <b>quote</b>", evidence=["line:2"]),
    ])  # fmt: skip
    md = rv.render_review_md(rnd, locale)
    assert label in md.lower() and "M1" in md
    assert "<b>" not in md  # reviewer text is data, never HTML
    response = rv.render_response_md({"paper_id": "W0001", "round": 1, "sections": [], "unassigned": ["K1"]}, locale)
    assert label in response.lower() and "K1" in response


# --- the submittable rules ---------------------------------------------------------------------


def _built(ws: Workspace, svc: PaperService) -> str:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    with ws.transaction():
        ws.commit(
            [
                NewEvent(type="paper.built", actor=Actor.user(), subject=paper.id, data={"ok": True, "stage": "done"}),
                NewEvent(type="paper.status_changed", actor=Actor.user(), subject=paper.id,
                         data={"from": "draft", "to": "built", "action": "build"}),
            ]
        )  # fmt: skip
    return paper.id


def _review(svc: PaperService, pid: str, blockers: list[str], **kw: Any) -> None:
    """A finished round that reviewed the current sources (as the review job records it)."""
    svc.start_review(pid, actor=Actor.agent("reviewer"), **kw)
    svc.finish_review(
        pid,
        actor=Actor.agent("reviewer"),
        summary={"blockers": len(blockers), "majors": 0, "minors": 1, "open_blockers": blockers,
                 "sources_sha256": svc._gates(pid)[1]},
    )  # fmt: skip


def _review_gates(svc: PaperService, pid: str) -> dict[str, dict[str, Any]]:
    return {g["gate"]: g for g in svc.gates(pid) if g["gate"].startswith("review")}


def test_submittable_needs_a_self_check_without_open_blockers(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    pid = _built(workspace, svc)
    assert set(_review_gates(svc, pid)) == {"review_missing"}
    _review(svc, pid, ["M1", "K2"])
    gates = _review_gates(svc, pid)
    assert set(gates) == {"review_blockers"} and gates["review_blockers"]["items"] == ["M1", "K2"]
    with pytest.raises(InvalidPaperTransition) as info:
        svc.mark(pid, "submittable")
    assert "review_blockers" in info.value.details["gates"]
    # the user accepts one blocker explicitly (an unknown id is refused), then the rest
    with pytest.raises(ReviewItemNotFound):
        svc.accept_review(pid, reason="checked by hand", items=["M9"])
    svc.accept_review(pid, reason="the number was checked by hand", items=["m1"])
    assert _review_gates(svc, pid)["review_blockers"]["items"] == ["K2"]
    paper = svc.accept_review(pid, reason="hidden text is from the venue template")
    assert paper.last_review["accepted"] == ["M1", "K2"] and _review_gates(svc, pid) == {}
    with pytest.raises(ReviewNothingToAccept):
        svc.accept_review(pid, reason="again")
    accepted = [e for e in workspace.events.read_all() if e.type == "paper.review_accepted"]
    assert [e.data["items"] for e in accepted] == [["M1"], ["K2"]] and accepted[0].actor.kind == "user"
    # a new round starts from its own blockers: earlier acceptances do not carry over
    _review(svc, pid, ["M1"])
    assert _review_gates(svc, pid)["review_blockers"]["items"] == ["M1"]
    # an aborted round (the job stopped) leaves the last finished round as it was
    svc.start_review(pid, actor=Actor.agent("reviewer"), job_id="J0009", rounds_done=0)
    svc.finish_review(pid, actor=Actor.system("review"), aborted=True)
    assert svc.get(pid).last_review["round"] == 2 and svc.get(pid).status == "revising"


def test_a_clean_round_or_a_waiver_passes_the_review_gate(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    clean = _built(workspace, svc)
    _review(svc, clean, [])
    assert _review_gates(svc, clean) == {}
    waived = _built(workspace, svc)
    from orange_core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):  # an acceptance needs a reason
        svc.accept_review(waived, reason="  ")
    paper = svc.accept_review(waived, reason="the co-authors reviewed it; no AI review for this venue")
    assert paper.review_waived and paper.review_waived["reason"].startswith("the co-authors")
    assert _review_gates(svc, waived) == {}


def test_the_round_cap_counts_the_rounds_of_one_job(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    pid = _built(workspace, svc)
    _review(svc, pid, [], job_id="J0001", rounds_done=0, max_rounds=2)
    _review(svc, pid, [], job_id="J0001", rounds_done=1, max_rounds=2)
    with pytest.raises(InvalidPaperTransition) as info:
        svc.start_review(pid, actor=Actor.agent("reviewer"), rounds_done=2, max_rounds=2)
    assert info.value.details["reason"] == "rounds_exhausted"
    # a new job has its own cap; the default comes from paper.toml ([review] max_rounds = 2)
    assert svc.read_toml(pid).review.max_rounds == 2
    _review(svc, pid, [], job_id="J0002", rounds_done=0)
    assert svc.get(pid).review_round == 3


def test_only_a_built_or_revised_paper_can_be_reviewed(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T")
    with pytest.raises(InvalidPaperTransition):
        svc.check_reviewable(paper.id)
    pid = _built(workspace, svc)
    assert svc.check_reviewable(pid).id == pid
    svc.mark(pid, "cancel")
    with pytest.raises(InvalidPaperTransition):
        svc.check_reviewable(pid)


def test_what_follows_a_round() -> None:
    from orange_core.papers.reviewing import _next

    st = {"rounds": 2, "sections": [["introduction", "Introduction"]], "revise_blocked": None}
    major = {"origin": "methods", "severity": "major", "section": "introduction"}
    check = {"origin": "check", "severity": "blocker", "section": "introduction"}
    assert _next({"items": [check, {**major, "severity": "minor"}]}, 1, st) == "clean"  # Orange's findings need the authors
    assert _next({"items": [major]}, 1, st) == "revise"
    assert _next({"items": [major]}, 2, st) == "rounds_exhausted"  # no unreviewed revision after the last round
    assert _next({"items": [{**major, "section": None}]}, 1, st) == "nothing_to_revise"
    assert _next({"items": [major]}, 1, {**st, "revise_blocked": "off"}) == "revise_off"
    assert _next({"items": [major]}, 1, {**st, "revise_blocked": "ai_text_prohibited"}) == "ai_text_prohibited"


# --- review findings: failed reviewers, hyphenated quotes, author data, outdated rounds, Markdown -----


def _st(**kw: Any) -> dict[str, Any]:
    base = {"paper_id": "W0001", "rounds": 2, "sections": [["introduction", "Introduction"]], "revise_blocked": None,
            "locale": "en"}  # fmt: skip
    base.update(kw)
    return base


def test_a_round_whose_reviewers_failed_is_no_clean_self_check() -> None:
    from orange_core.papers.reviewing import _next, settle_round

    failed = {"error": {"code": "runtime.provider_error", "message": "outage"}, "model": None}
    visible = {"lines": [[1, line] for line in LINES], "report": {}}
    rnd = settle_round(_st(), {}, visible, failed, failed, round_no=1, job_id="J0001", created_at="2026-11-29T00:00:00Z")
    assert {r["status"] for r in rnd.reviewers.values()} == {"failed"}
    checks = [i for i in rnd.items if i.code == "reviewer_failed"]
    assert len(checks) == 2 and all(i.severity == "blocker" for i in checks)
    assert "methods and statistics reviewer" in checks[0].issue and "runtime.provider_error" in checks[0].issue
    assert rv.open_blockers(rnd.items) == [i.id for i in checks]  # they block the submittable state
    assert rnd.stats["failed_reviewers"] == ["methods", "citations"]
    last = {"items": [i.model_dump() for i in rnd.items], "failed_reviewers": ["methods", "citations"]}
    assert _next(last, 1, _st()) == "reviewer_failed"  # never "clean"
    # one failed reviewer is enough
    ok = {"output": {"summary": "fine", "items": []}, "model": "demo:gpt"}
    one = settle_round(_st(), {}, visible, ok, failed, round_no=1, job_id=None, created_at="x")
    assert [i.args["reviewer"] for i in one.items if i.code == "reviewer_failed"] == ["citations"]
    zh = rv.check_items({}, language="zh-CN", failed=[{"role": "methods", "error": "x"}])
    assert "方法与统计审稿人" in zh[0].issue


def test_a_compound_hyphenated_at_the_line_end_is_found() -> None:
    q = rv.QuoteIndex(["We propose a state-of-the-", "art method for graphs.", "We used claude-", "opus-4-5 to revise."])
    assert q.find("a state-of-the-art method") == 1
    assert q.find("We used claude-opus-4-5 to revise") == 3
    assert q.find("a state of the art method") == 1  # the last resort: hyphens ignored on both sides
    assert rv.QuoteIndex(["a large improve-", "ment"]).find("a large improvement") == 1  # hyphenation still works


def test_lines_with_the_authors_personal_data_are_found() -> None:
    lines = [
        "A Study of Visible Things",
        "Ada Lovelace",
        "Analytical Engine Lab, London",
        "ada@example.org",
        "Charles Babbage and Ada",  # the name broken across two lines: both
        "Lovelace (2024) showed that",
        "the analytical engine lab",  # case does not matter
        "Results of the Analytical Engine",
        "and ada@exam-",
        "ple.org wrote",
        "王伟",
        "本文由王伟完成",
    ]
    hits = rv.personal_lines(
        lines, ["Ada Lovelace", "ada@example.org", "Analytical Engine Lab, London", "Analytical Engine Lab", "王伟"]
    )
    assert hits == {1, 2, 3, 4, 5, 6, 8, 9, 10, 11}
    # a first name or a family name alone is no author's name
    assert rv.personal_lines(["Ada wrote this", "in the end.", "Lovelace (2024) showed"], ["Ada Lovelace"]) == set()
    assert rv.personal_lines(["linear models"], ["Li Na"]) == set()  # word boundaries
    assert rv.personal_lines(["anything"], ["", "  "]) == set()
    for line in ("J¨org M¨uller showed", "JÖRG MÜLLER"):  # accents as a PDF has them
        assert rv.personal_lines([line], ["Jörg Müller"]) == {0}, line


@pytest.mark.parametrize(
    "lines",
    [
        ["The engine of Jörg Müller1 is older."],  # the mark of a footnote
        ["1Jörg Müller showed"],
        ["as shown by Jörg12", "13Müller in"],  # a class that numbers the lines for the reviewers
        ["as shown by Jörg Mül-12", "13", "ler in"],
        ["by Jörg∗ Müller"],
        ["1Zarquon Institute, Zephyrtown7"],
        ["Zarquon Institute", "Zephyrtown"],
        ["ORCID0000-0002-1825-00975"],
        ["李雷12", "13明提出"],
        ["by An Li2"],
        ["writetojoerg@engine.exampleorJörg"],  # a line set so tightly that the PDF has no spaces
        ["write to joerg@engine.ex-", "ample."],
    ],
)
def test_what_stands_between_or_beside_the_letters_of_a_name_hides_no_line(lines: list[str]) -> None:
    tokens = ["Jörg Müller", "Zarquon Institute, Zephyrtown", "0000-0002-1825-0097", "李雷明", "An Li", "joerg@engine.example"]
    assert rv.personal_lines(["Plain words.", *lines, "Plain words."], tokens) == set(range(1, len(lines) + 1))
    # another word is no name: a short one needs its borders
    assert rv.personal_lines(["the mean linear model", "An Lin showed", "than lime", "Müller (2024)", "Jörg said"], tokens) == set()


@pytest.mark.parametrize(
    ("name", "lines"),
    [
        ("Li Na", ["cells with Li, Na and K ions", "The Li/Na ratio", "a Li-Na alloy", "Li 76", "Na 102", "with Li", "0.3", "Na"]),
        ("He Xiangyu", ["Kaiming He, Xiangyu Zhang, Shaoqing Ren"]),
        ("Lin Yue", ["Yutong Lin, Yue Cao"]),
        ("Yang Chen", ["Wei Yang, Chen Liu, Yang Cheng"]),
        ("Liu Yixuan", ["Ziming Liu,", "Yixuan Wang"]),
        ("Zhang Xin", ["Zhang Xinyi and Zhang Xinyu"]),
        ("Max Min", ["the max, min and mean", "max/min"]),
        ("Andrew Ng", ["the engine of Andrew Ngo"]),
    ],
)
def test_lines_that_only_resemble_a_name_stay_in_the_text(name: str, lines: list[str]) -> None:
    assert rv.personal_lines(lines, [name]) == set()
    assert rv.personal_lines([*lines, f"as {name} showed"], [name]) == {len(lines)}


def test_external_manuscripts_get_their_own_hidden_text_wording() -> None:
    inputs = {"hidden": {"pieces": {"low_contrast": 1}, "characters": {}, "pages_affected": [1]}}
    own = rv.check_items(inputs, language="en")[0]
    other = rv.check_items(inputs, language="en", external=True)[0]
    assert own.code == "hidden_text" and "submitted paper" in own.issue
    assert other.code == "hidden_text_external" and other.severity == "blocker"
    assert "manipulate" in other.issue and "editor" in other.required_change
    assert "submitted" not in other.issue and "sources" not in other.required_change
    zh = rv.check_items(inputs, language="zh-CN", external=True)[0]
    assert "稿件" in zh.issue and "编辑" in zh.required_change


def test_text_a_trimmed_figure_cuts_off_is_a_minor_finding_not_the_hidden_text_blocker() -> None:
    """``\\includegraphics[trim, clip]`` cuts text off a figure: stripped like hidden text, but no sign of
    hiding on purpose — a minor ``clipped_figure`` item, never the ``hidden_text`` blocker."""
    figure_only = {"hidden": {"pieces": {"clipped_figure": 4}, "characters": {}, "pages_affected": [1]}}
    for external in (False, True):
        found = rv.check_items(figure_only, language="en", external=external)
        assert [(i.code, i.severity) for i in found] == [("clipped_figure", "minor")], found
        assert "4 pieces" in found[0].issue and "crop the figure file" in found[0].required_change
    zh = rv.check_items(figure_only, language="zh-CN")[0]
    assert "裁剪" in zh.issue
    both = {"hidden": {"pieces": {"clipped_figure": 4, "covered": 1, "clipped": 2}, "characters": {}, "pages_affected": [2]}}
    found = {i.code: i for i in rv.check_items(both, language="en")}
    assert found["hidden_text"].severity == "blocker" and found["hidden_text"].args["count"] == 3
    assert found["hidden_text"].args["reasons"] == "clipped, covered"
    assert found["clipped_figure"].severity == "minor"


def test_text_orange_could_not_decode_is_a_warning_in_the_user_s_language() -> None:
    """Glyphs of fonts without a usable Unicode mapping (``HiddenTextReport.undecodable``): the reviewers
    saw U+FFFD there. A minor item (no blocker), worded for the own paper or someone else's manuscript,
    and a line of review.md."""
    undecodable = [
        {"font": "SomeFont-Identity-H", "reason": "unknown_collection", "glyphs": 3, "pages": [1, 2]},
        {"font": "Other", "reason": "unmapped_cid", "glyphs": 2, "pages": [2]},
    ]
    inputs = {"hidden": {"pieces": {}, "characters": {}, "pages_affected": [], "undecodable": undecodable}}
    [own] = rv.check_items(inputs, language="en")
    assert (own.code, own.severity, own.args) == (
        "undecodable_text", "minor", {"count": 5, "fonts": "Other, SomeFont-Identity-H", "pages": "1, 2"}
    )
    assert "5 glyphs" in own.issue and "page(s) 1, 2" in own.issue and "�" in own.issue
    assert "build again" in own.required_change
    [other] = rv.check_items(inputs, language="en", external=True)
    assert other.code == "undecodable_text_external" and other.severity == "minor"
    assert "manuscript" in other.issue and "build" not in other.required_change
    zh_own = rv.check_items(inputs, language="zh-CN")[0]
    zh_other = rv.check_items(inputs, language="zh-CN", external=True)[0]
    assert "读不出" in zh_own.issue and "重新编译" in zh_own.required_change
    assert "稿件" in zh_other.issue and "自己阅读" in zh_other.required_change
    assert rv.check_items({"hidden": {"undecodable": []}}, language="en") == []
    rnd = ReviewRound(paper_id="W1", round=1, created_at="2026-11-29T00:00:00Z",
                      hidden_text={"pieces": {}, "characters": {}, "undecodable": undecodable})  # fmt: skip
    assert "5 glyphs in the font(s) Other, SomeFont-Identity-H" in rv.render_review_md(rnd, "en")
    assert "字体 Other, SomeFont-Identity-H 中的 5 个字形" in rv.render_review_md(rnd, "zh-CN")


def test_reviewer_text_cannot_carry_markdown_links_or_images() -> None:
    from orange_core.papers.review_report import render_review_report

    evil = "Fine. ![x](https://evil.example/?q=secret) [click](https://evil.example) <img src=x> `code` | cell"
    rnd = ReviewRound(paper_id="W0001", round=1, reviewers={"methods": {"status": "ok", "summary": "[1]: https://evil.example"}},
                      items=[ReviewItem(id="M1", origin="methods", severity="major", issue=evil, required_change=evil,
                                        quote=evil, evidence=["line:2"], section="related_work")])  # fmt: skip
    md = rv.render_review_md(rnd, "en")
    response = rv.render_response_md(
        {"paper_id": "W0001", "round": 1, "unassigned": [],
         "sections": [{"section": "intro", "heading": "Intro", "status": "revised", "notes": [evil],
                       "responses": [{"item_id": "M1", "action": "changed", "change": evil}]}]}, "en")  # fmt: skip
    report = render_review_report(
        {"paper_id": "W0001", "locale": "en", "title": evil, "dir": "papers/W0001"}, "J0001",
        {"outcome": "done", "revisions": [{"round": 1, "sections": [{"section": "intro", "heading": evil, "status": "revised",
                                                                    "responses": [], "notes": [evil]}]}]},
    )  # fmt: skip
    for text in (md, response, report):
        assert "](" not in text and "![" not in text and "<img" not in text, text
        assert "\n[1]:" not in text
    assert "`line:2`" in md  # Orange's own references stay code spans
    assert evil.split()[0] in response and "Notes for you" in response
    assert "notes for you" in report


def test_the_review_gate_needs_a_round_of_the_current_text(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    pid = _built(workspace, svc)
    _review(svc, pid, [])
    assert _review_gates(svc, pid) == {}
    # the text changes after the clean round: that round no longer stands for the paper
    folder = workspace.root / svc.get(pid).dir
    intro = folder / "sections" / "introduction.tex"
    intro.write_text(intro.read_text(encoding="utf-8") + "\nA sentence written after the self-check.\n", encoding="utf-8")
    gates = _review_gates(svc, pid)
    assert set(gates) == {"review_outdated"} and gates["review_outdated"]["round"] == 1
    # the user may accept the round for the current text (recorded with the sources' fingerprint) …
    paper = svc.accept_review(pid, reason="only a typo was fixed after the self-check")
    assert paper.last_review["accepted_sources_sha256"] == svc._gates(pid)[1]
    assert _review_gates(svc, pid) == {}
    accepted = [e for e in workspace.events.read_all() if e.type == "paper.review_accepted"]
    assert accepted[-1].data["sources_sha256"] == svc._gates(pid)[1] and accepted[-1].data["items"] == []
    with pytest.raises(ReviewNothingToAccept):
        svc.accept_review(pid, reason="nothing is left to accept")
    # … which covers only that text
    intro.write_text(intro.read_text(encoding="utf-8") + "\nAnother change.\n", encoding="utf-8")
    assert set(_review_gates(svc, pid)) == {"review_outdated"}
    # a new round of the current text passes again
    _review(svc, pid, [])
    assert _review_gates(svc, pid) == {}


def test_opening_a_round_twice_opens_it_once(workspace: Workspace) -> None:
    from orange_core.explore.testing import make_demo_services
    from orange_core.papers.reviewing import _r_begin, _r_record

    svc = PaperService(workspace)
    pid = _built(workspace, svc)
    services = make_demo_services(workspace)
    st = _st(paper_id=pid, title="T", dir=svc.get(pid).dir)
    first = _r_begin(services, st, "J0001", 0, "J0001:a0:r0:begin")
    # the step runs again (a crash after the commit, before its result was recorded)
    again = _r_begin(services, st, "J0001", 0, "J0001:a0:r0:begin")
    assert first == again == {"round": 1, "aborted": None}
    paper = svc.get(pid)
    assert paper.status == "reviewing" and paper.review_round == 1
    assert not [e for e in workspace.events.read_all() if e.type == "paper.reviewed"]  # nothing was aborted
    visible = {"lines": [[1, "x"]], "numbered": "L1| x", "report": {}, "sources_sha256": svc._gates(pid)[1]}
    ok = {"output": {"summary": "", "items": []}, "model": "demo:gpt"}
    recorded = _r_record(services, st, "J0001", 1, visible, {}, ok, ok, "2026-11-29T00:00:00Z", "J0001:a0:r0:record")
    assert recorded["round"] == 1 and svc.get(pid).last_review["round"] == 1
    # recording twice records once; a round that is no longer open is never recorded silently
    _r_record(services, st, "J0001", 1, visible, {}, ok, ok, "2026-11-29T00:00:00Z", "J0001:a0:r0:record")
    assert len([e for e in workspace.events.read_all() if e.type == "paper.reviewed"]) == 1
    with pytest.raises(InvalidPaperTransition) as info:
        _r_record(services, st, "J0001", 1, visible, {}, ok, ok, "2026-11-29T00:00:00Z", "J0001:a1:r0:record")
    assert info.value.details["reason"] == "round_not_open"
