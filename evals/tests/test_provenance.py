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


#: The CI tex job's build of pv-empirical-zh (Ubuntu: ctex's default Fandol fonts, no /ToUnicode).
CI_PDF = Path(__file__).resolve().parents[2] / "packages/orange-core/tests/papers/data/xdvipdfmx-20250410-fandol.pdf"


@pytest.mark.parametrize(
    "heading",
    ["References", "REFERENCES", "R EFERENCES", "7 References", "VII. REFERENCES", "A. Bibliography",
     "参考文献", "参 考 文 献", "5 参考文献", "第 5 章 参考文献", "参考文献：", "  References  "],
)  # fmt: skip
def test_the_reference_list_is_cut_at_its_heading_however_it_is_typeset(heading: str) -> None:
    text = f"1 Introduction\nThe score is 0.8134.\n{heading}\n[1] A. Author. 2020. doi:10.48550/arxiv.2005.14165.\n"
    assert count_printed_unsourced(text, allowed={"0.8134"})["unsourced_numbers"] == 0, heading


def test_a_heading_word_inside_a_sentence_does_not_cut() -> None:
    text = "The References below list 77.7 works.\nSee the Bibliography of 88.8 items.\n"
    assert count_printed_unsourced(text)["examples"] == ["77.7", "88.8"]


def test_genuine_non_ascii_digits_still_count() -> None:
    """Decoded text: a full-width or Arabic-Indic number is still a number (the lint refuses them in model
    text); garbage code points never get here (an undecodable PDF falls back to the sources)."""
    assert count_printed_unsourced("1 方法\n准确率为 ９５.３ 和 ٩٥ 。\n")["examples"] == ["９５.３", "٩٥"]


def test_the_ci_pdf_of_a_chinese_paper_is_read_through_its_fonts_collection() -> None:
    """The Fandol PDF that made the CI tex job count 13 unsourced numbers: decoded, the DOIs of its
    Chinese reference list are cut off and its only numbers are the ledger values."""
    text, undecodable = provenance._pdf_text(CI_PDF)
    assert text is not None and undecodable == []
    assert "参考文献" in text.splitlines() and "31.5, 29.75" in text
    assert count_printed_unsourced(text, allowed={"31.5", "29.75"}) == {"unsourced_numbers": 0, "examples": []}


class _Toml:
    title, keywords, sections, appendix = "T", [], ["introduction"], []


class _Papers:
    def values(self, paper_id: str, *, write: bool) -> object:
        return type("V", (), {"by_key": lambda self: {}})()

    def read_toml(self, paper_id: str, *, sync: bool) -> _Toml:
        return _Toml()


def test_a_pdf_with_undecodable_fonts_is_not_counted(tmp_path: Path) -> None:
    """Glyphs Orange cannot decode (here a font without /ToUnicode in the Adobe-Identity collection,
    whose codes pypdf would read as the digits 9 and 5): the sources stand in, and the paper is marked."""
    import io

    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
    from pypdf.generic import TextStringObject as T

    w = PdfWriter()
    desc = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/CIDFontType0"),
                             NameObject("/BaseFont"): NameObject("/Opaque"), NameObject("/CIDSystemInfo"): DictionaryObject(
                                 {NameObject("/Registry"): T("Adobe"), NameObject("/Ordering"): T("Identity"),
                                  NameObject("/Supplement"): NumberObject(0)})})  # fmt: skip
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type0"),
                             NameObject("/BaseFont"): NameObject("/Opaque"), NameObject("/Encoding"): NameObject("/Identity-H"),
                             NameObject("/DescendantFonts"): ArrayObject([w._add_object(desc)])})  # fmt: skip
    page = w.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 700 Td <003900350039> Tj ET")
    page[NameObject("/Contents")] = w._add_object(stream)
    buf = io.BytesIO()
    w.write(buf)
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "main.pdf").write_bytes(buf.getvalue())
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "introduction.tex").write_text("We reach 12.5 here.\n", encoding="utf-8")
    got = provenance.printed_check(tmp_path, _Papers(), "W0001", build_ok=True)
    assert got["method"] == "sources" and got["printed_examples"] == ["12.5"]
    assert got["pdf_unreadable"] == ["Opaque (unknown_collection, 3 glyphs)"]
    m = provenance_metrics([{"written": True, "sections": 1, **got}])
    assert m["unsourced_numbers"] is None and m["papers_pdf_unreadable"] == 1


def _helvetica_pdf(pages: int, *, password: str | None = None) -> bytes:
    """``pages`` pages; the first prints a number the sources do not have."""
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = PdfWriter()
    helvetica = w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                                NameObject("/BaseFont"): NameObject("/Helvetica")}))  # fmt: skip
    for i in range(pages):
        page = w.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): helvetica})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 72 700 Td (%s) Tj ET" % (b"The accuracy is 87.65 percent." if i == 0 else b"Page"))
        page[NameObject("/Contents")] = w._add_object(stream)
    if password is not None:
        w.encrypt(user_password=password, owner_password=password, algorithm="RC4-128")
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("pdf", "reason"),
    [(lambda: _helvetica_pdf(301), "too_many_pages"), (lambda: _helvetica_pdf(1, password="secret"), "encrypted"),
     (lambda: b"%PDF-1.7\nnot a PDF at all", "invalid_pdf"), (lambda: None, "not_found")],
)  # fmt: skip
def test_a_built_pdf_the_reader_refuses_is_not_counted(tmp_path: Path, pdf: object, reason: str) -> None:
    """A built PDF extract_visible_text refuses (pypdf alone would read the first two): the sources
    stand in, but the paper is marked and the gate is not computed — a printed number the sources do not
    have (here 87.65) must never pass the gate unseen."""
    data = pdf()  # type: ignore[operator]
    (tmp_path / "build").mkdir()
    if data is not None:
        (tmp_path / "build" / "main.pdf").write_bytes(data)
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "introduction.tex").write_text("We reach the target here.\n", encoding="utf-8")
    got = provenance.printed_check(tmp_path, _Papers(), "W0001", build_ok=True)
    assert got["method"] == "sources" and got["pdf_unreadable"] == [f"unreadable PDF ({reason})"]
    m = provenance_metrics([{"written": True, "sections": 1, **got}])
    assert m["unsourced_numbers"] is None and m["papers_pdf_unreadable"] == 1


def test_a_readable_built_pdf_is_counted_and_no_build_is_not_unreadable(tmp_path: Path) -> None:
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "main.pdf").write_bytes(_helvetica_pdf(1))
    got = provenance.printed_check(tmp_path, _Papers(), "W0001", build_ok=True)
    assert got == {"printed": 1, "method": "pdf", "printed_examples": ["87.65"]}
    # no TeX (build_ok None) or a failed build (build_failed covers it): the sources, nothing marked
    for build_ok in (None, False):
        got = provenance.printed_check(tmp_path, _Papers(), "W0001", build_ok=build_ok)
        assert got["method"] == "sources" and "pdf_unreadable" not in got


async def test_a_paper_whose_pdf_text_is_unreadable_fails_the_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ds = load_set("provenance", "v0")
    ds = ds.model_copy(update={"items": ds.items[:2]})

    async def write_one(ctx: object, item: object, usage: object) -> dict[str, object]:
        return {"outcome": "done", "written": True, "build_ok": True, "sections": 6, "printed": 0, "method": "sources",
                "pdf_unreadable": ["Opaque (unknown_collection, 3 glyphs)"], "unsourced": 0, "unknown_keys": 0,
                "raw": 0}  # fmt: skip

    monkeypatch.setattr(provenance, "write_one", write_one)
    ctx = RunContext(runtime="demo", literature_mode="replay", scratch=tmp_path, log=lambda _: None)
    result = await provenance.run(ds, ctx)
    assert result.run_errors == 2 and all(f["pdf_unreadable"] for f in result.failures)
    assert result.metrics["unsourced_numbers"] is None and any("cannot decode" in n for n in result.notes)
    assert result.status == "error" or any(g["status"] == "n/a" for g in result.gates)


def test_the_ctex_fontset_hook_leaves_the_template_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ORANGE_EVALS_CTEX_FONTSET``: the generated main.tex of a ctex class asks for the fontset
    (``\\PassOptionsToClass`` before ``\\documentclass``); other classes and the templates are untouched, and
    the hook is gone afterwards."""
    from orange_core.papers import build

    def fake(template_text: str, **kw: object) -> str:
        return template_text

    monkeypatch.setattr(build, "render_main", fake)
    with provenance.ctex_fontset("fandol"):
        out = build.render_main("% h\n\\documentclass[UTF8]{ctexart}\n\\begin{document}x\\end{document}\n")
        english = build.render_main("\\documentclass{article}\n")
    assert out.splitlines()[1:3] == ["\\PassOptionsToClass{fontset=fandol}{ctexart}", "\\documentclass[UTF8]{ctexart}"]
    assert english == "\\documentclass{article}\n" and build.render_main is fake
    with provenance.ctex_fontset(None):
        assert build.render_main is fake
    with pytest.raises(ValueError), provenance.ctex_fontset("fandol}{x"):
        pass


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
