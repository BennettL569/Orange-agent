from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

import pytest
from orange_core.papers.worddoc import build_reference_docx, check_reference_docx, docx_text, missing_passages
from orange_core.papers.wordtex import WordSource

STYLES = """<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:asciiTheme="minorHAnsi" w:eastAsiaTheme="minorEastAsia"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:styleId="Normal"><w:rPr><w:rFonts w:asciiTheme="minorHAnsi"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:pPr/><w:rPr><w:rFonts w:asciiTheme="majorHAnsi" w:eastAsiaTheme="majorEastAsia"/><w:color w:val="2E74B5" w:themeColor="accent1"/><w:sz w:val="52"/><w:szCs w:val="52"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:rPr><w:color w:val="2E74B5" w:themeColor="accent1"/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:rPr><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:rPr><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ImageCaption"><w:pPr><w:jc w:val="left"/></w:pPr><w:rPr><w:i/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="TableCaption"><w:pPr/><w:rPr><w:iCs/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="CaptionedFigure"><w:pPr><w:jc w:val="left"/></w:pPr></w:style>
<w:style w:type="table" w:styleId="Table"><w:tblPr><w:tblInd w:w="0" w:type="dxa"/></w:tblPr></w:style>
</w:styles>"""


def make_docx(paragraphs: list[str], *, footnotes: list[str] | None = None, styles: str = STYLES) -> bytes:
    def xml_paragraph(text: str) -> str:
        return "<w:p><w:r><w:t xml:space=\"preserve\">" + escape(text) + "</w:t></w:r></w:p>"

    document = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + "".join(xml_paragraph(p) for p in paragraphs) + "</w:body></w:document>"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, text in (("word/document.xml", document), ("word/styles.xml", styles), ("word/footnotes.xml", '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">' + "".join(xml_paragraph(p) for p in footnotes or []) + "</w:footnotes>")):
            info = zipfile.ZipInfo(name, (2020, 1, 2, 3, 4, 6))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text.encode())
    return output.getvalue()


def test_reference_style_patch_is_deterministic_and_keeps_zip_dates() -> None:
    default = make_docx([])
    first = build_reference_docx(default, "zh-CN")
    second = build_reference_docx(default, "zh-CN")
    assert first == second
    with zipfile.ZipFile(io.BytesIO(default)) as before, zipfile.ZipFile(io.BytesIO(first)) as after:
        assert [i.date_time for i in before.infolist()] == [i.date_time for i in after.infolist()]
        styles = after.read("word/styles.xml").decode()
    assert 'w:ascii="Times New Roman"' in styles
    assert 'w:eastAsia="宋体"' in styles
    assert 'w:eastAsia="黑体"' in styles
    assert '<w:sz w:val="36"/>' in styles
    assert '<w:sz w:val="28"/>' in styles
    assert '<w:sz w:val="24"/>' in styles
    assert '<w:color w:val="000000"/>' in styles
    assert styles.count('<w:jc w:val="center"/>') >= 3
    assert "<w:tblBorders>" in styles
    assert 'w:type="firstRow"' in styles
    assert "<w:cantSplit/>" in styles
    assert check_reference_docx(first) is None


def test_reference_docx_refusals() -> None:
    valid = make_docx([])
    assert check_reference_docx(valid) is None
    assert check_reference_docx(b"not a zip") == "not_docx"
    with zipfile.ZipFile(io.BytesIO(valid)) as source:
        parts = {info.filename: source.read(info) for info in source.infolist()}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for name, data in parts.items():
            target.writestr(name, data)
        target.writestr("word/vbaProject.bin", b"macro")
    assert check_reference_docx(output.getvalue()) == "macro"
    assert check_reference_docx(b"x" * (20 * 1024 * 1024 + 1)) == "too_large"


def test_docx_text_includes_footnotes_and_refuses_doctype() -> None:
    data = make_docx(["Body text"], footnotes=["Footnote text"])
    assert docx_text(data) == ["Body text", "Footnote text"]
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        styles = source.read("word/styles.xml")
        document = source.read("word/document.xml")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        target.writestr("word/styles.xml", styles)
        target.writestr("word/document.xml", b"<!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]>" + document)
    with pytest.raises(ValueError, match="DOCTYPE"):
        docx_text(output.getvalue())


def source_of(tex: str) -> WordSource:
    lines = tex.splitlines()
    return WordSource(tex=tex, line_map=[("papers/W0001/sections/main.tex", n + 1) for n in range(len(lines))], figures=[], issues=[], counts={})


def test_coverage_accepts_a_clean_document_and_reads_footnotes() -> None:
    source = source_of("\\begin{document}\nA complete sentence with distinctive words.\\footnote{A useful note}\n\\end{document}")
    data = make_docx(["A complete sentence with distinctive words."], footnotes=["A useful note"])
    assert missing_passages(source, docx_text(data)) == []


def test_coverage_finds_a_dropped_sentence_table_cell_and_caption() -> None:
    source = source_of(
        "\\begin{document}\nFirst sentence stays. This entire sentence vanished.\n"
        "\\begin{tabular}{ll}\nkept & missing unique cell\\\\\n\\end{tabular}\n"
        "\\caption{An absent caption}\n\\end{document}"
    )
    paragraphs = ["First sentence stays.", "kept"]
    missing = missing_passages(source, paragraphs)
    text = " ".join(item[1] for item in missing)
    assert "entire sentence vanished" in text
    assert "missing unique cell" in text
    assert "absent caption" in text
    assert all(line >= 1 for line, _ in missing)


def test_coverage_joins_superscript_digits() -> None:
    source = source_of("98\\textsuperscript{1}")
    assert missing_passages(source, ["981"]) == []


@pytest.mark.parametrize("before", ["\\begin{tabular}{ll} aa & bbb\\\\[2pt] ccc & ddd\\end{tabular}", "line\\\\$x$"])
def test_coverage_stays_on_after_a_row_break(before: str) -> None:
    source = source_of("\\begin{document}\n" + before + "\n\nA whole sentence that vanished entirely.\n\\end{document}")
    missing = missing_passages(source, ["aa", "bbb", "ccc", "ddd", "line"])
    assert "whole sentence that vanished entirely" in " ".join(text for _, text in missing)
