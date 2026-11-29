"""The grounded outline (``orange_core.papers.outline``): claims grounding, outline.md round trip in
both languages, the scaffold outline, claims.json; and the refusals of ``check_writable``."""

from __future__ import annotations

import json
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.papers import PaperService
from orange_core.papers.errors import AiTextProhibited
from orange_core.papers.outline import (
    GroundingContext,
    claims_grounding_json,
    ground_outline,
    parse_outline_md,
    render_outline_md,
)
from orange_core.papers.scaffold import outline_md
from orange_core.papers.states import InvalidPaperTransition
from orange_core.workspace import Workspace

SECTIONS = [("introduction", "Introduction"), ("method", "Method"), ("proofs", "Proofs")]
CTX = GroundingContext(
    sections=SECTIONS, value_keys=["R0001.acc"], citable=["good2024"], figures=["figures/curve.pdf"]
)


def _draft(**claims: Any) -> dict[str, Any]:
    return {
        "summary": "Main message.",
        "sections": [
            {"name": "method", "goal": "Explain it.", "points": ["p1"], "claims": ["C1"]},
            {"name": "nonsense", "goal": "x"},
            {"name": "method", "goal": "duplicate"},
        ],
        "claims": list(claims.values()),
    }


def test_claims_are_grounded_weakened_or_dropped() -> None:
    outline = ground_outline(
        _draft(
            a={
                "id": "C1",
                "text": "Better accuracy.",
                "kind": "quantitative",
                "support": [
                    {"kind": "ledger", "ref": "\\ov{R0001.acc}"},
                    {"kind": "ledger", "ref": "R0009.x"},
                ],
            },
            b={
                "id": "C2",
                "text": "Beats X.",
                "kind": "comparative",
                "support": [{"kind": "citation", "ref": "fake2020"}],
                "weaker": "Competitive with X.",
            },
            c={
                "id": "C3",
                "text": "Faster.",
                "kind": "quantitative",
                "support": [{"kind": "section", "ref": "method"}],
            },
            d={
                "id": "C1",
                "text": "Theorem holds.",
                "kind": "theoretical",
                "support": [{"kind": "section", "ref": "proofs"}],
            },
            e={
                "id": "C5",
                "text": "Uses the figure.",
                "kind": "comparative",
                "support": [{"kind": "figure", "ref": "fig:figures/curve.pdf"}],
            },
        ),
        CTX,
        paper_id="W0001",
        title="T",
        language="en",
    )
    by = {c.id: c for c in outline.claims}
    assert by["C1"].status == "grounded" and [s.ref for s in by["C1"].support] == ["R0001.acc"]
    assert [s.ref for s in by["C1"].rejected] == ["R0009.x"]
    assert (
        by["C2"].status == "weakened"
        and by["C2"].text == "Competitive with X."
        and by["C2"].original == "Beats X."
    )
    assert by["C2"].kind.value == "qualitative"
    # a section argument does not support a number
    assert by["C3"].status == "dropped"
    # a repeated id gets the next free one; a theoretical claim is kept
    theorem = next(c for c in outline.claims if c.text == "Theorem holds.")
    assert theorem.id not in ("C1",) and theorem.status == "kept"
    assert by["C5"].status == "grounded"
    # only the paper's sections, in paper.toml order, once each
    assert [s.name for s in outline.sections] == ["introduction", "method", "proofs"]
    assert outline.section("method").goal == "Explain it." and "C1" in outline.section("method").claims
    assert outline.counts() == {"grounded": 2, "kept": 1, "weakened": 1, "dropped": 1}
    claims = json.loads(claims_grounding_json(outline) or "{}")["claims"]
    assert {"claim": "Better accuracy.", "source_ids": ["ledger:R0001.acc"]} in claims
    assert all(c["source_ids"] for c in claims)


def test_no_claims_json_without_sources() -> None:
    outline = ground_outline(
        {"summary": "", "sections": [], "claims": []}, CTX, paper_id="W1", title="T", language="en"
    )
    assert claims_grounding_json(outline) is None and len(outline.sections) == 3


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_outline_md_round_trip(lang: str) -> None:
    outline = ground_outline(
        _draft(a={"id": "C1", "text": "Better.", "kind": "quantitative", "support": [{"kind": "ledger", "ref": "R0001.acc"}]},
               b={"id": "C2", "text": "Prior work [x].", "kind": "comparative", "support": [{"kind": "citation", "ref": "good2024"}]}),
        CTX, paper_id="W0001", title="T", language=lang,
    )  # fmt: skip
    text = render_outline_md(outline, intro="intro")
    again = ground_outline(
        parse_outline_md(text, sections=SECTIONS), CTX, paper_id="W0001", title="T", language=lang
    )
    assert again.model_dump() == outline.model_dump()


def test_an_edited_outline_cannot_add_an_unsupported_number_claim() -> None:
    outline = ground_outline(_draft(), CTX, paper_id="W0001", title="T", language="en")
    text = render_outline_md(outline, intro="intro")
    text = text.replace("## Claims {#claims}\n", "## Claims {#claims}\n\n- **C7** (quantitative) Best everywhere.\n"
                        "- **C8** (comparative) Better than X — evidence: `[@good2024]`\n")  # fmt: skip
    again = ground_outline(
        parse_outline_md(text, sections=SECTIONS), CTX, paper_id="W0001", title="T", language="en"
    )
    by = {c.id: c for c in again.claims}
    assert by["C7"].status == "dropped" and by["C8"].status == "grounded"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Our method outperforms all baselines.", "comparative"),
        ("We are the new state of the art on every benchmark.", "comparative"),
        ("It reaches 95% accuracy.", "quantitative"),
        ("It is better than X.", "comparative"),
        ("Training is faster.", "comparative"),
        ("我们的方法优于所有基线。", "comparative"),
        ("准确率提升明显。", "comparative"),
    ],
)
def test_a_claim_needs_evidence_whatever_its_label(text: str, kind: str) -> None:
    """The model's ``kind`` label does not decide whether a claim needs evidence (skill rule 3)."""
    outline = ground_outline(
        _draft(a={"id": "C1", "text": text, "kind": "qualitative"},
               b={"id": "C2", "text": text, "kind": "qualitative", "weaker": "It is a method."},
               c={"id": "C3", "text": text, "kind": "qualitative", "weaker": "It beats every baseline less clearly."},
               d={"id": "C4", "text": text, "kind": "qualitative", "support": [{"kind": "citation", "ref": "good2024"}]}),
        CTX, paper_id="W0001", title="T", language="en",
    )  # fmt: skip
    by = {c.id: c for c in outline.claims}
    assert by["C1"].status == "dropped" and by["C1"].labelled_as == "qualitative"
    assert by["C2"].status == "weakened" and by["C2"].text == "It is a method."
    assert by["C3"].status == "dropped"  # a weaker wording that still compares does not count
    assert by["C4"].status == "grounded" and by["C4"].kind == kind


def test_theoretical_claims_argued_in_the_paper_may_compare() -> None:
    proof = [{"kind": "section", "ref": "proofs"}]
    outline = ground_outline(
        _draft(a={"id": "C1", "text": "The bound is tighter than the union bound and holds in O(n^2) time.",
                  "kind": "theoretical", "support": proof},
               b={"id": "C2", "text": "The bound is tighter than the union bound.", "kind": "theoretical"},
               c={"id": "C3", "text": "It outperforms every baseline.", "kind": "theoretical", "support": proof}),
        CTX, paper_id="W0001", title="T", language="en",
    )  # fmt: skip
    by = {c.id: c for c in outline.claims}
    assert by["C1"].status == "kept" and by["C1"].kind == "theoretical"
    assert by["C2"].status == "dropped"  # no proof in the paper: a comparison needs evidence
    assert by["C3"].status == "dropped"  # an empirical comparison is never carried by an argument


def test_an_edited_claim_without_a_label_is_classified_too() -> None:
    outline = ground_outline(_draft(), CTX, paper_id="W0001", title="T", language="en")
    text = render_outline_md(outline, intro="intro")
    text = text.replace("## Claims {#claims}\n", "## Claims {#claims}\n\n- **C9** We beat every baseline.\n"
                        "- We are 3x faster than anything.\n- **C10** We describe the encoder.\n")  # fmt: skip
    again = ground_outline(
        parse_outline_md(text, sections=SECTIONS), CTX, paper_id="W0001", title="T", language="en"
    )
    by = {c.text: c for c in again.claims}
    assert by["We beat every baseline."].status == "dropped"
    assert by["We are 3x faster than anything."].status == "dropped"
    assert by["We describe the encoder."].status == "kept"


def test_the_scaffold_outline_parses(workspace: Workspace) -> None:
    from orange_core.i18n import t

    paper = PaperService(workspace).create(title="T", type="theory", actor=Actor.user())
    toml = PaperService(workspace).read_toml(paper.id)
    text = outline_md(toml)
    sections = [(n, n.replace("-", " ").capitalize()) for n in toml.sections]
    from orange_core.papers.scaffold import section_title

    sections = [(n, section_title(n, "en")) for n in toml.sections]
    placeholders = [t("papers.outline.message", "en"), t("papers.outline.evidence", "en")]
    draft = parse_outline_md(text, sections=sections, placeholders=placeholders)
    assert [s["name"] for s in draft["sections"]] == list(toml.sections)
    assert all(s["points"] == [] for s in draft["sections"])  # the hint bullets are not points


def test_check_writable_refusals(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    papers = PaperService(workspace)
    paper = papers.create(title="T", venue="venue/neurips", actor=Actor.user())
    profile = papers.venues.get("venue/neurips")
    assert profile.ai_policy is not None
    strict = profile.model_copy(
        update={"ai_policy": profile.ai_policy.model_copy(update={"ai_text_allowed": False})}
    )
    monkeypatch.setattr(papers.venues, "get", lambda vid: strict)
    with pytest.raises(AiTextProhibited):
        papers.check_writable(paper.id)
    monkeypatch.undo()
    papers.check_writable(paper.id)
    papers.mark(paper.id, "archive", actor=Actor.user())
    with pytest.raises(InvalidPaperTransition):
        papers.check_writable(paper.id)
