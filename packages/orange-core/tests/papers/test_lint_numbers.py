"""lint-numbers: the exemption rules of docs/dev/WRITING.md §4, the math-mode loophole, suggestions."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.papers import PaperService
from orange_core.papers.lint import lint_text
from orange_core.papers.values import PaperValue
from orange_core.workspace import Workspace


def numbers(text: str, **kwargs: Any) -> list[tuple[str, str]]:
    report = lint_text(text, file="s.tex", **kwargs)
    return [(f.number or "", f.context) for f in report.findings if f.code == "unsourced_number"]


@pytest.mark.parametrize(
    "text",
    [
        "In 2019 and in the 1990s, and in 2020年.",
        "See Section 3.2, Sections 3 and 4, Figure~2, Fig.~3, Table 1, Tab. 2, Eq. (4), Eqs. 5 and 6, \\S 3, Appendix 2.",
        "Theorem 1, Lemma 2, Corollary 3, Algorithm 1, line 12, Step 3, Assumption 2.",
        "见第 3 节、第2章、图 4、表 1、式 (2)、定理 3 和附录 1。",
        "GPT-4, ResNet50, F1, L2, COVID-19, Llama-3, 3D, 2D, the 1st and 22nd.",
        "Our contributions: (1) a method, (2) a proof and (3) a benchmark.",
        "\\ov{R0001.acc} and \\ovn{R0001.acc}; \\orangeraw{0.001}; [@vaswani2017attention, p. 12] and [@a1; @b2].",
        "\\label{sec:3} \\ref{fig:2} \\eqref{eq:4} \\cref{tab:1} \\url{https://x.org/1/2} \\href{https://x.org/9}{text}",
        "\\includegraphics[width=0.8\\linewidth]{figures/a2.pdf} \\input{sections/part2}",
        "\\vspace{3pt}\\hspace*{2em}\\setlength{\\tabcolsep}{4pt}\\kern2pt\\penalty10000 \\parindent=0pt",
        "\\begin{tabular}{p{3cm}l@{}} a & b \\\\[2pt] \\multicolumn{2}{c}{x} \\\\ \\cmidrule(lr){1-2} \\end{tabular}",
        "\\renewcommand{\\arraystretch}{1.2} \\resizebox{0.9\\linewidth}{!}{x} \\scalebox{0.8}{y}",
        "\\begin{figure}[htbp] \\textcolor[rgb]{0.1,0.2,0.3}{red} \\end{figure} \\todo{fix 99 later}",
        "% 77.7 in a comment\nFine. \\% sign % 12 is a comment too",
        "$x^2 + y_{12} = 10^{-3} + 2^{16}$ and $\\frac{1}{2}$ and \\(n = 3\\) and \\[ a_{i+1} = 2 a_i \\]",
        "\\begin{equation} f(x) = x^{128} + 7 \\end{equation}",
        "\\begin{comment} 42 is hidden \\end{comment}",
    ],
)
def test_exempt(text: str) -> None:
    assert numbers(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We reach 93.2\\% accuracy.", [("93.2", "text")]),
        ("It is 10x faster with 5k samples and 3GB.", [("10", "text"), ("5", "text"), ("3", "text")]),
        ("We trained 1,000 models for 12 hours.", [("1,000", "text"), ("12", "text")]),
        ("batch size 2048 for 2000 GPU-hours", []),  # 4-digit 1900-2099 is a year (documented loophole)
        ("准确率为95.1\\%，提升 3 个点。", [("95.1", "text"), ("3", "text")]),
        ("A bare 95.1% starts a TeX comment, so 7 is not text.", [("95.1", "text")]),
        ("$\\gamma = 0.99$, $n = 12$ and $42$ seeds", [("0.99", "math"), ("12", "math"), ("42", "math")]),
        ("\\begin{align} L &= 12.5 \\end{align}", [("12.5", "math")]),
        ("$\\text{accuracy 77}$ and $\\text{acc} 77$", [("77", "text"), ("77", "math")]),
        ("$e^{0.5}$", [("0.5", "math")]),
        (
            "\\begin{lstlisting}\nlr = 0.003\n\\end{lstlisting} and \\verb|x=5|",
            [("0.003", "listing"), ("5", "listing")],
        ),
        ("\\section{Results on 14 datasets}", [("14", "text")]),
        ("\\caption{Accuracy is 93.1 here}", [("93.1", "text")]),
        ("\\footnote{Measured 4.5 times.}", [("4.5", "text")]),
        ("\\newcommand{\\acc}{93.2}", [("93.2", "text")]),
        ("Numbers in brackets [12] are not citations.", [("12", "text")]),
        ("Table 1 shows 93.4 and 2 more", [("93.4", "text"), ("2", "text")]),
    ],
)
def test_reported(text: str, expected: list[tuple[str, str]]) -> None:
    assert numbers(text) == expected


def test_value_keys_are_checked_and_suggested() -> None:
    value = PaperValue(
        key="R0001.acc", value=0.8134, number="0.8134", unit="", text="0.8134", run_id="R0001", experiment_id="E0001",
        point_id=None, entry_id="led_1", name="acc", split=None, seed=None, step=None, ledger_unit=None,
        source_file="x", source_line=None,
    )  # fmt: skip
    report = lint_text(
        "We get 0.8134 and \\ov{R0001.acc} and \\ov{R0009.f1} and \\ov{bad key!}.",
        file="s.tex",
        values={"R0001.acc": value},
    )
    found = [(f.code, f.number, f.key, f.suggestion) for f in report.findings]
    assert found == [
        ("unsourced_number", "0.8134", None, "R0001.acc"),
        ("unknown_value_key", None, "R0009.f1", None),
        ("invalid_value_key", None, "bad key!", None),
    ]
    assert report.keys_used == ["R0001.acc", "R0009.f1"]
    assert [(f.line, f.column) for f in report.findings][:1] == [(1, 8)]


def test_raw_numbers_are_listed() -> None:
    report = lint_text("Learning rate \\orangeraw{0.001} over \\orangeraw{3 epochs}.", file="s.tex")
    assert report.ok and [r.text for r in report.raw] == ["0.001", "3"]


def test_lint_a_paper(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T", points=[paper_ws["point"]])
    folder = workspace.root / paper.dir
    rid = paper_ws["for_paper"]
    (folder / "sections/results.tex").write_text("Accuracy \\ov{" + rid + ".acc.s3}.\n", encoding="utf-8")
    (folder / "sections/experiments.tex").write_text(
        "\\section{Experiments}\nWe get 0.8134 here.\n\\input{sections/results}\n% 55 ignored\n",
        encoding="utf-8",
    )
    report = svc.lint_numbers(paper.id)
    assert [(f.file, f.line, f.number, f.suggestion) for f in report.findings] == [
        (f"{paper.dir}/sections/experiments.tex", 2, "0.8134", f"{rid}.acc.s3")
    ]
    assert f"{paper.dir}/sections/results.tex" in report.files
    assert svc.get(paper.id).last_lint["findings"] == 1
    events = len(workspace.events.read_all())
    svc.lint_numbers(paper.id)  # same result: not recorded again
    assert len(workspace.events.read_all()) == events


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # a reference word must start a word (review findings)
        ("The baseline 72.4 BLEU", [("72.4", "text")]),
        ("a notable 12.3 points better", [("12.3", "text")]),
        ("The online 95.2 accuracy", [("95.2", "text")]),
        ("intersection 95.3", [("95.3", "text")]),
        ("configure 95.3", [("95.3", "text")]),
        ("a counterpart 95.3 and a showcase 88", [("95.3", "text"), ("88", "text")]),
        # a list continues only with integers, and after a comma only as a list
        ("As shown in Table 2, 81.3 of the samples", [("81.3", "text")]),
        ("In Figure 3, 72 percent of runs failed", [("72", "text")]),
        ("Sections 2.1 and 2.2", [("2.2", "text")]),  # documented: only integers continue a list
        ("Table 1,234 samples", [("1,234", "text")]),
        # CJK: a one-character word must not end a compound
        ("这代表 95.3 的结果，方式 7。", [("95.3", "text"), ("7", "text")]),
        # printed arguments are scanned
        ("\\item[95.3\\%] first", [("95.3", "text")]),
        ("\\setcounter{acc}{953}Accuracy \\theacc", [("953", "text")]),
        ("\\addtocounter{acc}{12}", [("12", "text")]),
        ("\\tag{95.3}", [("95.3", "text")]),
        ("\\url{95.3} and \\nolinkurl{88.1}", [("95.3", "text"), ("88.1", "text")]),
        ("\\footnotemark[95] \\footnote[7]{x}", [("95", "text"), ("7", "text")]),
        ("\\newcommand\\acc[1][95.3]{#1}", [("95.3", "text")]),
        ("\\href{77.7}{x}", [("77.7", "text")]),
        # a % in \verb or \url is no comment: the rest of the line is still prose
        ("\\verb|%| 95.3 and \\url{http://x/%} 88.1.", [("95.3", "text"), ("88.1", "text")]),
    ],
)
def test_review_loopholes_are_closed(text: str, expected: list[tuple[str, str]]) -> None:
    assert numbers(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Sections 3 and 4, Figures 2, 3 show it, Figure 3, 4 and 5, Tables 2--3, Steps 1 to 4.",
        "See Section 3, 4 and 5 (in Figure 2, 3).",
        "如图 3 所示，见表 2、3，由图 2，3 所示，附表 1，子图 2，第 3 章。",
        "\\tag{12} \\tag{3a}",
        "\\newcommand{\\x}[2]{#1 and ##2} \\url{https://arxiv.org/abs/2401.00001} \\href[x]{https://x.org/v2.1}{}",
        "approximately \\orangeraw{95} runs",
    ],
)
def test_review_exemptions_that_stay(text: str) -> None:
    assert numbers(text) == []
