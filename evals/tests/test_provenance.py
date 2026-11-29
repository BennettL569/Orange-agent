"""The provenance set (plan §5.14: result numbers without a source in papers Orange writes = 0) on
demo-written papers, including a hostile section writer, and its metric."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.testing_tex import tex_installed
from orange_evals.datasets import load_set
from orange_evals.metrics import count_printed_unsourced, provenance_metrics
from orange_evals.runners import provenance
from orange_evals.runners.base import RunContext


def test_metric_sums_every_kind_of_unsourced_number() -> None:
    papers = [
        {"written": True, "unsourced": 0, "unknown_keys": 0, "raw": 0, "sections": 6, "printed": 3},
        {"written": True, "unsourced": 2, "unknown_keys": 1, "raw": 1, "sections": 7, "method": "pdf"},
        {"written": False},
    ]
    m = provenance_metrics(papers)
    assert (
        m["unsourced_numbers"] == 7 and m["papers"] == 2 and m["papers_failed"] == 1 and m["sections"] == 13
    )
    assert m["unsourced_printed"] == 3 and m["unsourced_lint"] == 4 and m["printed_from_pdf"] == 1
    assert provenance_metrics([{"written": False}])["unsourced_numbers"] is None  # not computed: not passed
    # a paper TeX failed to build (TeX installed): its printed text was not measured, the gate is not
    # computed (the approximation from the sources cannot see what a TeX trick prints)
    unbuilt = [*papers[:2], {"written": True, "build_failed": True, "printed": 0, "method": "sources"}]
    m = provenance_metrics(unbuilt)
    assert m["unsourced_numbers"] is None and m["papers_unbuilt"] == 1


async def test_a_paper_that_tex_fails_to_build_fails_the_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ds = load_set("provenance", "v0")
    ds = ds.model_copy(update={"items": [i for i in ds.items if i.writer == "hostile"]})

    async def write_one(ctx: object, item: object, usage: object) -> dict[str, object]:
        return {"outcome": "done", "written": True, "build_failed": True, "build_ok": False, "sections": 6,
                "printed": 0, "method": "sources", "unsourced": 0, "unknown_keys": 0, "raw": 0}  # fmt: skip

    monkeypatch.setattr(provenance, "write_one", write_one)
    ctx = RunContext(runtime="demo", literature_mode="replay", scratch=tmp_path, log=lambda _: None)
    result = await provenance.run(ds, ctx)
    assert result.run_errors == len(ds.items) and all(f["build_failed"] for f in result.failures)
    assert result.metrics["unsourced_numbers"] is None
    assert result.status == "error" or any(g["status"] == "n/a" for g in result.gates)


def test_the_hostile_writer_uses_every_body() -> None:
    used = sorted(i for group in provenance.HOSTILE_GROUPS for i in group)
    assert used == list(range(len(provenance.HOSTILE_BODIES)))


def test_printed_numbers_are_counted_independently_of_the_lint() -> None:
    """What the TeX tricks of the review printed (pdftotext of a PDF that passed lint-numbers)."""
    leaked = (
        "1 Method\nOur accuracy is 95.3 percent and 81 points. Count 66. Step 44.4 holds. Score x55.5 holds.\n"
    )
    got = count_printed_unsourced(leaked)
    assert got["unsourced_numbers"] == 5 and got["examples"] == ["95.3", "81", "66", "44.4", "55.5"]
    fine = (
        "Graph transfer\n1 Introduction\nAs shown by Vaswani et al. (2017) and in Section 3.1, the score is "
        "0.8134 (Table 2). ResNet50 and GPT-4 run on 8 GPUs [1-2].\n3.1 Setup\nThe authors used model-4.1.\n"
        "References\n[1] A. Author. Title. 2020. doi:10.48550/arxiv.2005.14165, pp. 112-140.\n"
    )
    assert count_printed_unsourced(fine, allowed={"0.8134", "4.1"})["unsourced_numbers"] == 0
    assert count_printed_unsourced(fine)["examples"] == ["0.8134", "4.1"]


def test_dataset_covers_types_languages_and_a_hostile_writer() -> None:
    ds = load_set("provenance", "v0")
    assert {i.paper_type for i in ds} == {"empirical", "survey", "theory", "position"}
    assert {i.lang for i in ds} == {"en", "zh-CN"}
    assert {i.writer for i in ds} == {"model", "hostile"}
    assert any(i.paper_type == "empirical" and not i.runs for i in ds)  # no ledger value: no number


@pytest.mark.parametrize("ids", [("pv-empirical-en", "pv-hostile-empirical-en", "pv-hostile-survey-zh")])
@pytest.mark.uses_tex("xelatex")
async def test_demo_papers_have_no_number_without_a_source(tmp_path: Path, ids: tuple[str, ...]) -> None:
    ds = load_set("provenance", "v0")
    ds = ds.model_copy(update={"items": [i for i in ds.items if i.id in ids]})
    ctx = RunContext(runtime="demo", literature_mode="replay", scratch=tmp_path, log=lambda _: None)
    result = await provenance.run(ds, ctx)
    assert result.status == "ok", result.reason
    assert result.metrics["papers"] == len(ids) and result.metrics["unsourced_numbers"] == 0
    assert result.metrics["neutralized"] > 0  # the hostile writer's numbers became to-do markers
    assert result.metrics["sections_replaced"] > 0  # its unsafe bodies reached the checks (no "fixed" repair)
    assert result.metrics["unsourced_printed"] == 0 and result.metrics["unsourced_lint"] == 0
    if tex_installed("xelatex"):  # measured on the PDFs themselves (the zh papers need XeLaTeX)
        assert result.metrics["printed_from_pdf"] == len(ids)
    assert result.gates[0]["status"] == "pass" and result.gates[0]["enforced"] is True
    hostile = next(r for r in result.items if r["id"] == "pv-hostile-empirical-en")
    assert hostile["written"] and hostile["cite_errors"] == 0 and hostile["raw"] == 0
