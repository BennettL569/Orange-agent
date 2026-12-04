"""A paper that includes an Orange chart and an Orange table builds (needs TeX Live; skipped without)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from orange_core.papers import PaperService
from orange_core.results import ChartSpec, ResultsService, TableSpec
from orange_core.workspace import Workspace


@pytest.mark.needs_tex
def test_paper_with_an_orange_chart_and_table_builds(
    workspace: Workspace, make_run: Callable[..., Any]
) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.81}, {"name": "f1", "value": 0.7}])
    b = make_run("b", [{"name": "acc", "value": 0.86}, {"name": "f1", "value": 0.75}])
    papers = PaperService(workspace)
    paper = papers.create(title="Charts from the ledger", runs=[a.id, b.id], authors=["Ada Lovelace"])
    results = ResultsService(workspace)
    results.generate_chart(ChartSpec(name="acc", metrics=["acc", "f1"], runs=[a.id, b.id], title="Accuracy"))
    results.generate_table(TableSpec(name="main", metrics=["acc", "f1"], runs=[a.id, b.id], paper=paper.id))
    folder = workspace.root / paper.dir
    section = folder / "sections" / "introduction.tex"
    section.parent.mkdir(parents=True, exist_ok=True)
    section.write_text(
        "\\section{Introduction}\\label{sec:introduction}\n"
        f"Run {a.id} reaches \\ov{{{a.id}.acc}}.\n"
        "\\begin{figure}[h]\\centering\\includegraphics[width=0.6\\linewidth]{figures/acc.pdf}"
        "\\caption{Accuracy.}\\label{fig:acc}\\end{figure}\n"
        "\\begin{table}[h]\\centering\\input{tables/main}\\caption{Main results.}\\label{tab:main}\\end{table}\n",
        encoding="utf-8",
    )
    lint = papers.lint_numbers(paper.id)
    assert lint.ok, lint.findings
    result = papers.build(paper.id)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert result.pdf and (workspace.root / result.pdf).is_file()
