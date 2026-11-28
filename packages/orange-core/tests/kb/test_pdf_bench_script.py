"""scripts/bench_pdf_parsers.py — the PDF parser comparison harness (plan D8, M0 P2-10).

Metric functions, the LaTeX reference builder, arXiv download etiquette and the worker / runner
protocol. Everything is offline: PDFs are generated, the network is mocked.
"""

from __future__ import annotations

import gzip
import importlib.util
import io
import itertools
import json
import sys
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts" / "bench_pdf_parsers.py"


@pytest.fixture(scope="module")
def bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_pdf_parsers", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_pdf_parsers"] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --- worker side ------------------------------------------------------------------------------


def test_worker_side_imports_only_the_standard_library() -> None:
    """The worker runs inside MinerU's / Docling's own interpreter: the module top level must not need
    anything from the Orange workspace."""
    source = SCRIPT.read_text(encoding="utf-8")
    head = source.split("\nSCRIPT = ", 1)[0]
    imported = {line.split()[1].split(".")[0] for line in head.splitlines() if line.startswith(("import ", "from "))}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported - set(sys.stdlib_module_names)


def test_minimal_pdf_is_a_readable_pdf(bench: ModuleType, tmp_path: Path) -> None:
    from pypdf import PdfReader

    path = tmp_path / "m.pdf"
    path.write_bytes(bench.minimal_pdf("Hello (bench) \\ test"))
    reader = PdfReader(str(path))
    assert len(reader.pages) == 1
    assert "Hello (bench)" in (reader.pages[0].extract_text() or "")


def test_worker_env_is_clean_and_turns_telemetry_off(bench: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORANGE_SECRET_OPENAI", "sk-should-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-also-not")
    env = bench.worker_env({"MINERU_HOME": "/x"}, offline=True)
    assert "ORANGE_SECRET_OPENAI" not in env and "OPENAI_API_KEY" not in env
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "1" and env["MINERU_TELEMETRY_DISABLED"] == "1"
    assert env["DO_NOT_TRACK"] == "1" and env["HF_HUB_OFFLINE"] == "1" and env["MINERU_HOME"] == "/x"
    assert "HF_HUB_OFFLINE" not in bench.worker_env({}, offline=False)


def test_run_worker_parser_end_to_end(bench: ModuleType, tmp_path: Path) -> None:
    """pypdf through the real worker protocol: output text, events, peak memory, timing."""
    pdf = tmp_path / "in" / "doc.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(bench.minimal_pdf("Orange bench page"))
    broken = tmp_path / "in" / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\nnot really")
    docs = [bench.Doc(id="doc", pdf=pdf), bench.Doc(id="broken", pdf=broken)]
    cfg = bench.ParserConfig(name="pypdf", python=sys.executable, spec=bench.PARSERS["pypdf"])
    data = bench.run_worker_parser(cfg, docs, tmp_path / "out", doc_timeout=60, startup_timeout=60,
                                   offline=True, no_network=False)
    assert data["docs"]["doc"]["ok"] is True
    assert data["docs"]["broken"]["ok"] is False and data["docs"]["broken"]["error"]
    assert "Orange bench page" in (tmp_path / "out" / "doc.txt").read_text(encoding="utf-8")
    summary = data["summary"]
    assert summary["peak_rss_bytes"] > 1_000_000 and summary["startup_s"] is not None
    assert summary["install_bytes"] > 0 and summary["install_scope"] == "distributions"
    assert json.loads((tmp_path / "out" / "run.json").read_text())["summary"]["parser"] == "pypdf"


def test_run_worker_parser_reports_a_failed_startup(bench: ModuleType, tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(bench.minimal_pdf("x"))
    spec = bench.ParserSpec("nothing", 0, "no-such-adapter", "nothing", "MIT", ("json",))
    cfg = bench.ParserConfig(name="nothing", python=sys.executable, spec=spec)
    data = bench.run_worker_parser(cfg, [bench.Doc(id="d", pdf=pdf)], tmp_path / "out", doc_timeout=30,
                                   startup_timeout=30, offline=True, no_network=False)
    assert data["docs"]["d"]["ok"] is False
    assert data["docs"]["d"]["error"].startswith("startup:")


def test_run_worker_parser_survives_a_crash_and_a_hang(bench: ModuleType, tmp_path: Path) -> None:
    """A crashing document is marked failed and the worker restarts for the rest; a hanging one is
    killed at the per-document timeout."""
    names = {"a": b"fine", "b": b"CRASH", "c": b"fine too", "d": b"HANG", "e": b"last"}
    docs = []
    for name, data in names.items():
        (tmp_path / f"{name}.pdf").write_bytes(data)
        docs.append(bench.Doc(id=name, pdf=tmp_path / f"{name}.pdf"))
    spec = bench.ParserSpec("selftest", 0, "_selftest", "selftest", "MIT", ("json",))
    cfg = bench.ParserConfig(name="selftest", python=sys.executable, spec=spec)
    data = bench.run_worker_parser(cfg, docs, tmp_path / "out", doc_timeout=3, startup_timeout=30,
                                   offline=True, no_network=False)
    status = {doc: (row["ok"], row.get("error", "")) for doc, row in data["docs"].items()}
    assert status["a"] == (True, "") and status["c"] == (True, "") and status["e"] == (True, "")
    assert status["b"] == (False, "worker crashed (exit 9)")
    assert status["d"] == (False, "timeout")
    assert len(data["summary"]["attempts"]) == 3


def test_command_parser_runs_without_a_shell(bench: ModuleType, tmp_path: Path) -> None:
    """--command NAME=TEMPLATE: the hook for a parser on another machine (any program writing {out})."""
    pdf = tmp_path / "a b.pdf"  # a space must not split the argument
    pdf.write_bytes(bench.minimal_pdf("x"))
    code = "import sys,pathlib; pathlib.Path(sys.argv[2]).write_text('page one\\fpage two ' + sys.argv[1])"
    cfg = bench.ParserConfig(name="remote", command=f"{sys.executable} -c \"{code}\" {{pdf}} {{out}}")
    data = bench.run_command_parser(cfg, [bench.Doc(id="d", pdf=pdf)], tmp_path / "out", doc_timeout=30,
                                    offline=False, no_network=False)
    row = data["docs"]["d"]
    assert row["ok"] is True and row["pages_out"] == 2
    assert (tmp_path / "out" / "d.txt").read_text(encoding="utf-8").endswith(str(pdf))


def test_command_parser_without_output_fails(bench: ModuleType, tmp_path: Path) -> None:
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(bench.minimal_pdf("x"))
    cfg = bench.ParserConfig(name="remote", command=f"{sys.executable} -c pass")
    data = bench.run_command_parser(cfg, [bench.Doc(id="d", pdf=pdf)], tmp_path / "out", doc_timeout=30,
                                    offline=False, no_network=False)
    assert data["docs"]["d"] == {**data["docs"]["d"], "ok": False, "error": "no output"}


def test_network_sandbox_prefix_is_known_for_this_platform(bench: ModuleType) -> None:
    prefix = bench.network_sandbox_prefix()
    if sys.platform == "darwin":
        assert prefix[:2] == ["sandbox-exec", "-p"] and "deny network-outbound" in prefix[2]
    else:
        assert prefix in ([], ["unshare", "-rn"])


# --- LaTeX reference --------------------------------------------------------------------------


def test_strip_comments(bench: ModuleType) -> None:
    tex = "keep 50\\% here % a comment\nnext li%\n ne\n\\iffalse hidden \\fi shown"
    out = bench.strip_comments(tex)
    assert "50\\% here" in out and "a comment" not in out
    assert "next line" in out  # a comment eats its line break and the next line's indentation, as in TeX
    assert "hidden" not in out and "shown" in out


def test_collect_and_expand_macros(bench: ModuleType) -> None:
    tex = (
        "\\newcommand{\\R}{\\mathbb{R}}\n\\newcommand\\vect[1]{\\mathbf{#1}}\n"
        "\\newcommand{\\pair}[2][a]{(#1,#2)}\n\\def\\foo{bar}\n\\DeclareMathOperator*{\\argmax}{arg\\,max}\n"
        "\\newtheorem{thm}{Theorem}\n\\let\\eps\\varepsilon\n"
        "x in \\R, \\vect{v}, \\pair{b}, \\pair[c]{d}, \\foo, \\argmax, \\eps"
    )
    body, macros, theorems, _envs = bench.collect_macros(tex)
    assert "newcommand" not in body and "\\def" not in body
    assert theorems == {"thm": "Theorem"}
    expanded = bench.expand_macros(body, macros)
    assert "\\mathbb{R}" in expanded and "\\mathbf{v}" in expanded
    assert "(a,b)" in expanded and "(c,d)" in expanded and "bar" in expanded
    assert "\\operatorname{arg\\,max}" in expanded and "\\varepsilon" in expanded


def test_expand_macros_terminates_on_recursion(bench: ModuleType) -> None:
    _, macros, _, _ = bench.collect_macros("\\newcommand{\\loop}{a\\loop}")
    out = bench.expand_macros("\\loop", macros, passes=5)
    assert out.count("a") == 5


@pytest.mark.parametrize(
    ("latex", "expected"),
    [
        ("\\frac{\\partial u}{\\partial t} = \\nu \\nabla^2 u", "∂ u ∂ t = ν ∇ 2 u"),
        ("\\mathrm{softmax}(x_i)", "softmax ( x i )"),
        ("PE_{(pos,2i)} = sin(pos)", "PE ( pos , 2 i ) = sin ( pos )"),
        ("\\text{3$\\times$3, 64}", "3 × 3, 64"),
        ("\\left[ a \\\\[-.1em] b \\right]", "[ a b ]"),
        ("\\begin{pmatrix} 1 & 0 \\end{pmatrix}", "( 1 0 )"),
        ("\\sqrt{x} \\leq 0.5 \\label{eq:1}", "√ x ≤ 0.5"),
        ("a = b \\nonumber \\\\ c \\addtocounter{equation}{1}\\tag{\\theequation}", "a = b c"),
    ],
)
def test_latex_math_to_text(bench: ModuleType, latex: str, expected: str) -> None:
    assert bench.latex_math_to_text(latex) == expected


def test_tex_to_text_keeps_text_and_drops_markup(bench: ModuleType) -> None:
    tex = (
        "\\section{Intro}Text with a citation~\\cite{key} and Fig.~\\ref{fig:a}.\\footnote{A note.}\n"
        "\\begin{figure}[t]\\centering\\includegraphics[width=\\linewidth]{a.pdf}"
        "\\caption{A caption.}\\label{fig:a}\\end{figure}\n"
        "\\begin{tikzpicture}\\node {drawn label};\\end{tikzpicture}\n"
        "\\begin{itemize}\\item first\\item[(b)] second\\end{itemize}\n"
        "Schr\\\"odinger's \\emph{cat} --- costs \\$5 \\url{https://x.org/a_b}\n"
        "\\begin{equation}E = mc^2 \\label{eq}\\end{equation}"
    )
    conv = bench.TexToText()
    out = " ".join(conv.convert(tex).split())
    for word in ("Intro", "Text with a citation", "A note.", "A caption.", "first", "(b) second", "cat",
                 "costs $5", "https://x.org/a_b", "Schrodinger"):
        assert word in out, word
    for gone in ("key", "fig:a", "a.pdf", "drawn label", "linewidth", "\\"):
        assert gone not in out, gone
    assert conv.display_math == ["E = mc 2"]


def test_tex_tables_are_collected(bench: ModuleType) -> None:
    tex = (
        "\\begin{tabular}{l|cc}\\toprule Model & \\multicolumn{2}{c}{BLEU} \\\\ \\midrule\n"
        "ByteNet & 23.75 & \\\\ Ours & \\textbf{28.4} & $41.8$ \\\\[2pt] \\bottomrule\\end{tabular}"
    )
    conv = bench.TexToText()
    out = conv.convert(tex)
    assert conv.tables == [[["Model", "BLEU"], ["ByteNet", "23.75", ""], ["Ours", "28.4", "41.8"]]]
    assert "Ours 28.4 41.8" in out


def test_latex_reference_from_a_source_folder(bench: ModuleType, tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "main.tex", (
        "\\documentclass{article}\n\\newcommand{\\method}{OrangeNet}\n\\title{A \\method{} paper}\n"
        "\\author{Ada Lovelace}\n\\begin{document}\\maketitle\n\\input{sections/intro}\n"
        "\\input{../../outside}\n\\bibliography{refs}\n\\end{document}\n"
    ))
    _write(src / "sections" / "intro.tex", "\\section{Introduction} We propose \\method. % hidden\n")
    _write(src / "main.bbl", "\\begin{thebibliography}{1}\\bibitem{k} B.~Author. \\newblock A cited work."
                             "\\end{thebibliography}")
    _write(src / "supplement.tex", "no documentclass here")
    _write(tmp_path / "outside.tex", "SECRET OUTSIDE TEXT")
    ref = bench.latex_reference(src)
    assert ref.main == "main.tex"
    flat = " ".join(ref.text.split())
    for part in ("A OrangeNet paper", "Ada Lovelace", "Introduction We propose OrangeNet.", "References",
                 "B. Author. A cited work."):
        assert part in flat, part
    assert "SECRET" not in ref.text and "hidden" not in ref.text
    assert any("outside" in w for w in ref.warnings)


def test_latex_reference_rejects_a_pdf_wrapper(bench: ModuleType, tmp_path: Path) -> None:
    _write(tmp_path / "arxiv.tex", "\\documentclass{article}\\usepackage{pdfpages}\\begin{document}"
                                   "\\includepdf[pages=1-last]{paper.pdf}\\end{document}")
    with pytest.raises(ValueError, match="includepdf"):
        bench.latex_reference(tmp_path)


def test_latex_reference_needs_a_main_file(bench: ModuleType, tmp_path: Path) -> None:
    _write(tmp_path / "a.tex", "just a fragment")
    with pytest.raises(ValueError, match="main"):
        bench.latex_reference(tmp_path)


# --- normalisation and metrics ----------------------------------------------------------------


def test_text_tokens(bench: ModuleType) -> None:
    assert bench.text_tokens("The ﬁrst Café, x = 42; 中文 test") == ["the", "first", "cafe", "中", "文", "test"]


def test_dehyphenate(bench: ModuleType) -> None:
    text = "the compu-\ntation is physics-\ninformed; physics and informed. Learn\x02ing"
    out = bench.dehyphenate(text)
    assert "computation" in out and "physics-informed" in out and "Learning" in out


def test_prepare_output_removes_markup_and_linearises_math(bench: ModuleType) -> None:
    raw = ("# Title\n\n**Bold** text ![](data:image/png;base64,AAAA) [link](http://x)\n"
           "| a | b |\n|---|---|\n| 1 | 2 |\n<table><tr><td>c</td><td>3</td></tr></table>\n"
           "inline $\\alpha_i$ and $$\\frac{a}{b}$$ <!-- formula-not-decoded --> (cid:12)")
    out = bench.prepare_output(raw)
    assert "Title" in out and "#" not in out and "**" not in out and "base64" not in out
    assert "link" in out and "http" not in out and "---" not in out and "formula" not in out
    assert "α i" in out and "a b" in out and "cid" not in out
    assert any(line.split() == ["c", "|", "3", "|"] for line in out.splitlines())


def test_bag_scores(bench: ModuleType) -> None:
    recall, precision, f1 = bench.bag_scores(["a", "b", "b", "c"], ["b", "c", "d"])
    assert recall == pytest.approx(0.5) and precision == pytest.approx(2 / 3)
    assert f1 == pytest.approx(2 * 0.5 * (2 / 3) / (0.5 + 2 / 3))
    assert bench.bag_scores([], ["a"]) == (0.0, 0.0, 0.0)


def test_reading_order(bench: ModuleType) -> None:
    words = [f"w{i}" for i in range(120)]
    assert bench.reading_order(words, words) == 1.0
    swapped = words[60:] + words[:60]  # two columns read in the wrong order
    score = bench.reading_order(words, swapped)
    assert score is not None and 0.4 < score < 0.6
    assert bench.reading_order(words[:10], words[:10]) is None  # too few anchors
    assert bench.longest_increasing_subsequence([3, 1, 2, 5, 4]) == 3


def test_math_scores_and_control(bench: ModuleType) -> None:
    eq = bench.latex_math_to_text("L(\\theta) = \\sum_{i=1}^{N} \\log p_\\theta(x_i)")
    stream = bench.canon_math("intro text " + "L(θ) = ∑ i=1 N log pθ(xi)" + " more")
    found = bench.math_scores([eq], stream)
    assert found["math_total"] == 1 and found["math_found"] == 1.0 and found["math_score"] > 90
    missing = bench.math_scores([eq], bench.canon_math("completely unrelated words only"))
    assert missing["math_found"] == 0.0
    assert bench.math_scores(["x"], stream)["math_found"] is None  # shorter than 8 symbols: not counted


def test_canon_math_unifies_symbols(bench: ModuleType) -> None:
    assert bench.canon_math("x − y ⩽ 𝑧^{2}") == bench.canon_math("x-y≤z2")


def test_table_scores(bench: ModuleType) -> None:
    tables = [[["Model", "BLEU"], ["ByteNet", "23.75"], ["Ours", "28.4"]]]
    rows_on_lines = "Model BLEU\nByteNet 23.75\nOurs 28.4\n"
    good = bench.table_scores(tables, rows_on_lines, rows_on_lines)
    assert good["table_cells"] == 1.0 and good["table_rows"] == 1.0 and good["tables_structured"] == 0
    columns = "Model\nByteNet\nOurs\nBLEU\n23.75\n28.4\n"  # a column-wise extraction keeps cells, loses rows
    bad = bench.table_scores(tables, columns, columns)
    assert bad["table_cells"] == 1.0 and bad["table_rows"] == 0.0
    glued = bench.table_scores([[["27.94", "x1"]]], "1827.9427.88", "")
    assert glued["table_cells"] == 0.0  # a number must not be found inside a longer number
    md = "| Model | BLEU |\n|---|---|\n| Ours | 28.4 |\n"
    assert bench.table_scores(tables, bench.prepare_output(md), md)["tables_structured"] == 1


def test_boilerplate_ratio(bench: ModuleType) -> None:
    body = ["alpha beta gamma", "delta epsilon", "zeta eta theta", "iota kappa", "lambda mu", "nu xi omicron"]
    pages = ["\n".join(["Preprint under review", *(f"{w} {'vwxyz'[i - 1]}" for w in body), str(i)])
             for i in range(1, 6)]
    ratio = bench.boilerplate_ratio(pages)
    junk = 5 * len("Preprintunderreview") + sum(len(str(i)) for i in range(1, 6))
    total = sum(bench._visible(p) for p in pages)
    assert ratio == pytest.approx(junk / total)
    assert bench.boilerplate_ratio(["arXiv:1706.03762v7 [cs.CL] 2 Aug 2023 Attention"]) > 0.5
    assert bench.boilerplate_ratio(["just text", "other text", "more text"]) == 0.0


def test_garbage_ratio(bench: ModuleType) -> None:
    assert bench.garbage_ratio("A perfectly normal sentence.\n\x0cNext page, learn\x02ing.") == 0.0
    assert bench.garbage_ratio("(cid:12)(cid:13)") == 1.0
    assert bench.garbage_ratio("ab\ufffd\ue000") == pytest.approx(0.5)
    assert bench.garbage_ratio("Thisisaverylongrunofletterswithoutspaces") == 1.0
    assert bench.garbage_ratio("A t t e n t i o n") == 1.0
    # Chinese has no spaces between words: a long run of Han characters is ordinary text
    assert bench.garbage_ratio("本文提出一种基于物理信息神经网络的固体力学正问题与反问题求解框架并在多个算例中验证其有效性") == 0.0


def test_score_document_without_reference(bench: ModuleType) -> None:
    metrics = bench.score_document("page one text\x0cpage two text", None)
    assert metrics["pages_out"] == 2 and "text_f1" not in metrics and metrics["garbage"] == 0.0


# --- corpus, fetch, reports -------------------------------------------------------------------


def test_discover_docs_and_safe_ids(bench: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "1706.03762v7" / "src").mkdir(parents=True)
    (tmp_path / "1706.03762v7" / "paper.pdf").write_bytes(b"%PDF")
    (tmp_path / "My Paper (final).pdf").write_bytes(b"%PDF")
    (tmp_path / "notes.txt").write_text("x")
    papers = [bench.Paper(id="1706.03762v7", group="cs-ai", title="Attention")]
    docs = bench.discover_docs(tmp_path, papers)
    assert [d.id for d in docs] == ["1706.03762v7", "My_Paper_final"]
    assert docs[0].src is not None and docs[0].group == "cs-ai" and docs[1].src is None
    assert bench.safe_id("../../etc/passwd") == "etc_passwd"


def test_committed_paper_list(bench: ModuleType) -> None:
    papers = bench.load_papers(bench.DEFAULT_PAPERS)
    assert len(papers) == 10 and len({p.id for p in papers}) == 10
    groups = [p.group for p in papers]
    assert groups.count("cs-ai") == 5 and groups.count("eng") == 5


def _tar_gz(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_unpack_source(bench: ModuleType, tmp_path: Path) -> None:
    kind = bench.unpack_source(_tar_gz({"main.tex": b"\\documentclass{x}", "../evil.tex": b"no"}), tmp_path / "a")
    assert kind == "tar" and (tmp_path / "a" / "main.tex").exists() and not (tmp_path / "evil.tex").exists()
    assert bench.unpack_source(gzip.compress(b"\\documentclass{x}"), tmp_path / "b") == "single file"
    assert (tmp_path / "b" / "main.tex").read_bytes() == b"\\documentclass{x}"
    with pytest.raises(ValueError, match="PDF-only"):
        bench.unpack_source(gzip.compress(b"%PDF-1.5 ..."), tmp_path / "c")


def test_fetch_follows_arxiv_etiquette(bench: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """export.arxiv.org, >= 3 s between requests, a User-Agent without contact data."""
    clock = {"now": 1000.0}
    requests: list[tuple[float, str, str]] = []

    class Response(io.BytesIO):
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def urlopen(request: Any, timeout: float) -> Response:
        requests.append((clock["now"], request.full_url, request.get_header("User-agent")))
        if "/pdf/" in request.full_url:
            return Response(b"%PDF-1.5 fake")
        return Response(_tar_gz({"main.tex": b"\\documentclass{article}"}))

    monkeypatch.setattr(bench.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(bench.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(bench.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    papers = [bench.Paper(id="2101.00001v1"), bench.Paper(id="2101.00002v2")]
    assert bench.fetch_papers(papers, tmp_path) == 0
    assert [url for _, url, _ in requests] == [
        "https://export.arxiv.org/pdf/2101.00001v1", "https://export.arxiv.org/e-print/2101.00001v1",
        "https://export.arxiv.org/pdf/2101.00002v2", "https://export.arxiv.org/e-print/2101.00002v2",
    ]
    times = [t for t, _, _ in requests]
    assert all(b - a >= 3.0 for a, b in itertools.pairwise(times))
    assert all("@" not in ua and "mailto" not in ua for _, _, ua in requests)
    assert (tmp_path / "2101.00002v2" / "src" / "main.tex").exists()


def test_redact_home(bench: ModuleType) -> None:
    home = str(Path.home())
    assert bench.redact_home(f'{{"python": "{home}/envs/x/bin/python"}}') == '{"python": "~/envs/x/bin/python"}'


def test_fetch_refuses_a_destination_inside_the_repository(bench: ModuleType) -> None:
    args = bench.build_parser().parse_args(["fetch", "--dest", str(REPO / "papers-here")])
    assert args.func(args) == 2
    assert not (REPO / "papers-here").exists()


def test_score_all_separates_documents_that_were_not_run(bench: ModuleType, tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    for name in ("p1", "p2"):
        (corpus / name).mkdir(parents=True)
        (corpus / name / "paper.pdf").write_bytes(bench.minimal_pdf("x"))
    out = tmp_path / "out"
    _write(out / "runs" / "slow" / "p1.txt", "some text")
    (out / "runs" / "slow" / "run.json").write_text(json.dumps({
        "summary": {"parser": "slow", "peak_rss_bytes": 0},
        "docs": {"p1": {"doc": "p1", "ok": True, "error": "", "seconds": 2.0}},
    }))
    data = bench.score_all(out, bench.discover_docs(corpus))
    summary = data["summary"]["slow"]
    assert (summary["docs_ok"], summary["docs"], summary["not_run"], summary["errors"]) == (1, 1, 1, [])
    md = bench.results_markdown(data)
    assert "| 1/1 (1 not run) |" in md and "fail" not in md


def test_score_all_writes_metric_only_results_and_escaped_html(bench: ModuleType, tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    src = corpus / "p1" / "src"
    _write(src / "main.tex", "\\documentclass{article}\\begin{document}\\section{Results} Our method wins"
                             " clearly over every baseline we tried on the benchmark.\\end{document}")
    (corpus / "p1" / "paper.pdf").write_bytes(bench.minimal_pdf("x"))
    out = tmp_path / "out"
    runs = out / "runs" / "pypdf"
    _write(runs / "p1.txt", "Results\nOur method wins clearly over every baseline <script>x</script> if a < b & c")
    (runs / "run.json").write_text(json.dumps({
        "summary": {"parser": "pypdf", "version": "7", "peak_rss_bytes": 2**20, "startup_s": 0.1},
        "docs": {"p1": {"doc": "p1", "ok": True, "error": "", "seconds": 0.5}},
    }))
    docs = bench.discover_docs(corpus)
    data = bench.score_all(out, docs)
    row = data["results"]["pypdf"]["p1"]
    assert row["ok"] and 0.5 < row["text_recall"] <= 1.0 and row["s_per_page"] == 0.5
    assert data["summary"]["pypdf"]["docs_ok"] == 1
    assert "Our method" not in json.dumps(data)  # results carry metrics only, never paper text
    md = bench.results_markdown(data)
    assert "| pypdf |" in md
    index = bench.write_html(out, data, docs)
    page = (index.parent / "p1.html").read_text(encoding="utf-8")
    body = page.split("<body>", 1)[1]
    assert "<script" not in body and "a &lt; b &amp; c" in body
