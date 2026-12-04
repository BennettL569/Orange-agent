"""provenance-review (plan §5.14 provenance after the review job's revisions): the set, its failure
rules, the hostile reviser, and — where TeX is installed — the demo papers written, reviewed, revised,
built and measured on their PDFs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_evals.datasets import ProvenanceReviewItem, load_set
from orange_evals.gates import GATES
from orange_evals.runners import provenance, provenance_review
from orange_evals.runners.base import RunContext
from orange_evals.runtime import RuntimeUnavailable


def _ctx(tmp_path: Path) -> RunContext:
    return RunContext(runtime="demo", literature_mode="replay", scratch=tmp_path, log=lambda _: None)


def test_dataset_covers_languages_and_both_revisers() -> None:
    ds = load_set("provenance-review", "v0")
    assert ds.header.set == "provenance-review"
    assert all(isinstance(i, ProvenanceReviewItem) for i in ds)
    assert {i.lang for i in ds} == {"en", "zh-CN"}
    assert {(i.lang, i.reviser) for i in ds} == {
        (lang, r) for lang in ("en", "zh-CN") for r in ("model", "hostile")
    }
    # a revision is only measured from the second round on (review → revise → build → review)
    assert all(i.rounds >= 2 and i.runs and i.paper_type == "empirical" for i in ds)


def test_the_gate_is_rule_based() -> None:
    gate = next(g for g in GATES if g.set == "provenance-review")
    assert (gate.metric, gate.op, gate.threshold, gate.needs_llm) == ("unsourced_numbers", "<=", 0.0, False)


async def test_without_tex_the_set_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provenance_review, "missing_tex", lambda: "xelatex")
    with pytest.raises(RuntimeUnavailable):
        await provenance_review.run(load_set("provenance-review", "v0"), _ctx(tmp_path))


def _row(**over: Any) -> dict[str, Any]:
    row = {"outcome": "done", "reason": "clean", "written": True, "stage": "review", "rounds": 2,
           "revised_sections": 1, "rejected_sections": 0, "unrevised": False, "build_failed": False,
           "build_ok": True, "no_tex": False, "sections": 6, "printed": 0, "method": "pdf",
           "unsourced": 0, "unknown_keys": 0, "raw": 0}  # fmt: skip
    return {**row, **over}


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"revised_sections": 0, "unrevised": True}, "unrevised"),  # the review revised nothing
        ({"build_failed": True, "build_ok": False}, "build_failed"),
        ({"written": False, "outcome": "failed", "stage": "write"}, None),
    ],
)
async def test_a_paper_the_review_did_not_revise_or_build_fails_the_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: dict[str, Any], field: str | None
) -> None:
    ds = load_set("provenance-review", "v0")
    first = ds.items[0].id

    async def review_one(ctx: object, item: ProvenanceReviewItem, usage: object) -> dict[str, Any]:
        return _row(**override) if item.id == first else _row()

    monkeypatch.setattr(provenance_review, "missing_tex", lambda: None)
    monkeypatch.setattr(provenance_review, "review_one", review_one)
    result = await provenance_review.run(ds, _ctx(tmp_path))
    assert result.run_errors == 1 and result.status == "error"  # 1 of 4 papers is above the 10 % allowed
    failure = next(f for f in result.failures if f["id"] == first)
    if field is not None:  # and the gate is not computed: the set cannot pass vacuously
        assert failure[field] is True and result.metrics["unsourced_numbers"] is None


async def test_the_set_passes_when_every_paper_was_revised_and_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def review_one(ctx: object, item: ProvenanceReviewItem, usage: object) -> dict[str, Any]:
        return _row(revised_sections=2)

    monkeypatch.setattr(provenance_review, "missing_tex", lambda: None)
    monkeypatch.setattr(provenance_review, "review_one", review_one)
    ds = load_set("provenance-review", "v0")
    result = await provenance_review.run(ds, _ctx(tmp_path))
    assert result.metrics["unsourced_numbers"] == 0 and result.metrics["papers_unrevised"] == 0
    assert result.metrics["revised_sections"] == 2 * len(ds.items)
    assert result.gates[0]["status"] == "pass" and result.gates[0]["enforced"] is True


async def test_the_hostile_reviser_keeps_the_section_and_adds_number_tricks() -> None:
    inner = SimpleNamespace(describe=lambda: {"kind": "demo"})
    reviser = provenance_review._HostileReviser(inner)
    instructions = (
        "Revise the section. Values:\n\\ov{R0001.acc} = 0.875\n"
        "<current_text>\n\\section{Results}\nWe reach \\ov{R0001.acc}.\n</current_text>\n"
        "<items>\n- M1 [major] Report the variance.\n- M2 [minor] Name the split.\n</items>\n"
    )
    call = SimpleNamespace(instructions=instructions, prompt_ref="section_writer.revise@1")
    first = reviser._handler(call)
    assert first["body"].startswith("\\section{Results}\nWe reach \\ov{R0001.acc}.")
    for i in provenance_review.REVISE_BODIES:
        assert provenance.HOSTILE_BODIES[i].replace("%KEY%", "R0001.acc") in first["body"]
    assert [r["item_id"] for r in first["responses"]] == ["M1", "M2"]
    second = reviser._handler(call)  # every second answer carries the constructs that make it unsafe
    for i in provenance_review.UNSAFE_BODIES:
        assert provenance.HOSTILE_BODIES[i].replace("%KEY%", "R0001.acc") in second["body"]
    assert set(provenance_review.REVISE_BODIES) | set(provenance_review.UNSAFE_BODIES) == set(
        range(len(provenance.HOSTILE_BODIES))
    )
    assert reviser.describe()["hostile_reviser"] is True


@pytest.mark.needs_tex("xelatex")
async def test_demo_papers_revised_in_review_have_no_number_without_a_source(tmp_path: Path) -> None:
    """One paper per reviser (en model, zh-CN hostile): written, reviewed twice with revisions, built
    and measured on the PDF of the revised sources."""
    ds = load_set("provenance-review", "v0")
    ids = ("pr-empirical-en", "pr-hostile-zh")
    ds = ds.model_copy(update={"items": [i for i in ds.items if i.id in ids]})
    result = await provenance_review.run(ds, _ctx(tmp_path))
    assert result.status == "ok", result.reason
    m = result.metrics
    assert m["papers"] == len(ids) and m["papers_unrevised"] == 0 and m["unsourced_numbers"] == 0
    assert m["printed_from_pdf"] == len(ids) and m["builds_ok"] == len(ids)
    assert m["revised_sections"] >= len(ids)
    hostile = next(r for r in result.items if r["id"] == "pr-hostile-zh")
    assert hostile["rejected_sections"] > 0  # its unsafe revision was refused, the section kept
    assert hostile["neutralized"] > 0  # its typed numbers became to-do markers
    assert result.gates[0]["status"] == "pass" and result.gates[0]["enforced"] is True
