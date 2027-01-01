from __future__ import annotations

import base64
import io
import re
import shutil
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from orange_core.i18n import t
from orange_core.literature.library import LibraryEntry
from orange_core.papers import worddoc
from orange_core.papers.aiuse import Disclosure
from orange_core.papers.build import Prepared
from orange_core.papers.cite import CiteReport
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import BibConfig
from orange_core.papers.values import ValuesResult
from orange_core.papers.word import export, read_reference_doc
from orange_core.papers.worddoc import docx_text
from orange_core.papers.wordmacros import CHOICES

pytestmark = pytest.mark.needs_pandoc
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
JPEG = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")


def simple_pdf() -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Contents 4 0 R >>",
        b"<< /Length 31 >>\nstream\n0.2 0.4 0.8 rg 10 10 80 80 re f\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 5\n0000000000 65535 f \n"
    for offset in offsets[1:]:
        data += f"{offset:010d} 00000 n \n".encode()
    data += f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(data)


def entry(key: str, title: str, names: list[str], *, chinese: bool = False, conference: bool = False) -> LibraryEntry:
    return LibraryEntry(
        citekey=key,
        verified=True,
        retracted=False,
        csl={
            "id": key,
            "type": "paper-conference" if conference else "article-journal",
            "title": title,
            "author": [{"literal": name} if chinese else {"family": name, "given": "A."} for name in names],
            "issued": {"date-parts": [[2024]]},
            "container-title": "测试学报" if chinese else "Journal of Made-Up Tests",
            "volume": "12",
            "page": "1-12",
            "DOI": f"10.1000/{key}",
            "abstract": "must not be exported",
            "note": "must not be exported",
            "custom": {"private": True},
        },
    )


def sample(tmp_path: Path, *, language: str = "zh-CN", style_body: str | None = None) -> Prepared:
    chinese = language.startswith("zh")
    toml = PaperToml(
        id="W0001",
        title="图模型研究" if chinese else "Graph model study",
        paper_language=language,
        authors=[{"name": "张三", "affiliation": "示例大学"}, {"name": "李四"}] if chinese else [{"name": "Alice Zhang"}, {"name": "Bob Smith"}],
        keywords=["图模型", "测试"] if chinese else ["graphs", "testing"],
        sections=["abstract", "introduction", "method"],
        appendix=["supplement"],
    )
    body = style_body or ((
        "\\section{引言}\\label{sec:intro}\n"
        "研究得分是 \\ov{R0001.acc.test}，已有工作见 [@zh; @en; @conf]。"
        "图~\\ref{fig:result}、表~\\ref{tab:result}、式~\\eqref{eq:main} 与第~\\ref{sec:method}~节相互对应。\\footnote{脚注内容}\n"
        "\\begin{figure}\\centering\\includegraphics[width=0.8\\linewidth]{figures/result.png}\\caption{结果图}\\label{fig:result}\\end{figure}\n"
        "\\begin{table*}\\caption{结果表}\\label{tab:result}\\begin{tabular}{|m{2cm}|S|}\\toprule 方法 & 得分\\\\\\cmidrule(lr){1-2} Orange & \\ovn{R0001.acc.test}\\\\\\bottomrule\\end{tabular}\\end{table*}\n"
        "\\begin{equation}\\label{eq:main} y = x + 1 \\end{equation}\n"
        "\\begin{equation*} z = a \\tag{X} \\end{equation*}\n"
        "\\newtheorem{theorem}{定理}\n\\begin{theorem}\\label{thm:main}结论成立。\\end{theorem}\n"
        "定理~\\autoref{thm:main} 给出结论。\n"
    ) if chinese else (
        "The score is \\ov{R0001.acc.test}; prior work is [@en; @zh; @conf]. "
        "Figure~\\ref{fig:result} and equation~\\eqref{eq:main} agree.\\footnote{A footnote}\n"
        "\\begin{figure}\\includegraphics{figures/result.png}\\caption{Result figure}\\label{fig:result}\\end{figure}\n"
        "\\begin{equation}\\label{eq:main} y = x + 1 \\end{equation}\n"
    ))
    sources = {
        "sections/abstract.tex": "本文研究图模型并报告可复现结果。" if chinese else "This paper studies graph models.",
        "sections/introduction.tex": body,
        "sections/method.tex": "\\section{方法}\\label{sec:method}\n方法细节完整保留。" if chinese else "\\section{Method}\\label{sec:method}\nThe method is retained.",
        "sections/supplement.tex": "\\section{补充材料}\\label{app:supp}\n附录内容。" if chinese else "\\section{Supplement}\\label{app:supp}\nAppendix content.",
    }
    entries = [
        entry("zh", "中文文献示例", ["张一", "王二", "李三", "赵四"], chinese=True),
        entry("en", "A made-up English article", ["Smith", "Jones", "Brown", "Miller"]),
        entry("conf", "A made-up conference paper", ["Clark", "Davis", "Evans", "Green"], conference=True),
    ]
    disclosure = Disclosure(
        include=True,
        required=True,
        in_paper=["dedicated_section"],
        text="AI 使用声明内容。",
        tex="\\newcommand*\\orangedisclosuretext{AI 使用声明内容。}\n",
    )
    value = SimpleNamespace(key="R0001.acc.test", number="81.3", unit="\\%")
    return Prepared(
        paper_id="W0001",
        paper_dir=tmp_path,
        rel_dir="papers/W0001",
        toml=toml,
        template=SimpleNamespace(id="article-test"),
        bib=BibConfig(backend="bibtex", package="natbib", style="plainnat", cite_command="\\citep"),
        bib_fallback=False,
        values=ValuesResult(values=[value]),
        cite=CiteReport(cited=["zh", "en", "conf"], bib_keys=["zh", "en", "conf"]),
        sanitize=SimpleNamespace(),
        disclosure=disclosure,
        library=entries,
        sources=sources,
        figure_data={"figures/result.png": PNG, "figures/result.jpg": JPEG, "figures/result.pdf": simple_pdf()},
        sources_sha256="abc123",
    )


def unpacked(data: bytes) -> tuple[str, str, list[str], list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document = archive.read("word/document.xml").decode()
        styles = archive.read("word/styles.xml").decode()
        media = archive.namelist()
    paragraphs = docx_text(data)
    return document, styles, paragraphs, media


def test_chinese_sample_complete_and_reproducible(tmp_path: Path) -> None:
    prepared = sample(tmp_path)
    result, data = export(prepared, timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert data is not None
    document, styles, paragraphs, media = unpacked(data)
    text = "\n".join(paragraphs).replace("\xa0", " ")
    for expected in ("图模型研究", "张三", "李四", "本文研究图模型", "图模型", "测试", "81.3%", "结果图", "结果表", "脚注内容", "AI 使用声明内容", "补充材料", "定理 1"):
        assert expected in text
    assert "\\ov" not in text
    assert "[@" not in text
    assert "??" not in text
    assert "\\includegraphics" not in text
    assert "\\cmidrule" not in text
    assert "\\tag" not in text
    assert "(1)" in text
    assert "(X)" in text
    assert "图 1" in text
    assert "表 1" in text
    assert "[J" in text
    assert "[C" in text
    assert "et al." in text
    assert "等" in text
    assert text.index("参考文献") < text.index("补充材料")
    assert any(name.startswith("word/media/") for name in media)
    assert 'w:eastAsia="宋体"' in styles
    assert 'w:eastAsia="黑体"' in styles
    assert "Times New Roman" in styles
    assert not [warning for warning in result.warnings if warning.code == "text_missing"], [warning.model_dump() for warning in result.warnings]
    root = ElementTree.fromstring(document.encode())
    anchors = {node.attrib.get(f"{{{W}}}anchor") for node in root.iter(f"{{{W}}}hyperlink")}
    bookmarks = {node.attrib.get(f"{{{W}}}name") for node in root.iter(f"{{{W}}}bookmarkStart")}
    assert {anchor for anchor in anchors if anchor} <= bookmarks
    second, second_data = export(prepared, timeout_s=60)
    assert second.ok
    assert second_data == data


def test_soffice_conversion_when_available(tmp_path: Path) -> None:
    if not shutil.which("soffice"):
        pytest.skip("LibreOffice is not installed")
    result, data = export(sample(tmp_path), timeout_s=60)
    assert result.ok
    source = tmp_path / "paper.docx"
    source.write_bytes(data or b"")
    profile = tmp_path / "lo-profile"
    outcome = subprocess.run(
        ["soffice", "--headless", f"-env:UserInstallation={profile.as_uri()}", "--convert-to", "pdf", "--outdir", str(tmp_path), str(source)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if outcome.returncode == 0 and not (tmp_path / "paper.pdf").is_file():
        pytest.skip("this sandbox's LibreOffice returned without performing a conversion")
    assert outcome.returncode == 0, outcome.stderr.decode(errors="replace")
    assert (tmp_path / "paper.pdf").is_file()


def test_author_date_and_english_default_styles(tmp_path: Path) -> None:
    chinese = sample(tmp_path)
    result, data = export(chinese, csl="gb7714-2015-author-date", timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    text = "\n".join(docx_text(data or b""))
    assert "et al." in text
    assert "等" in text
    assert "2024" in text
    assert "[J" in text
    english = sample(tmp_path, language="en")
    numeric, numeric_data = export(english, csl="gb7714-2015-numeric", timeout_s=60)
    assert numeric.ok, [issue.model_dump() for issue in numeric.errors]
    numeric_text = "\n".join(docx_text(numeric_data or b""))
    assert "et al." in numeric_text
    assert "等" in numeric_text
    default, default_data = export(english, timeout_s=60)
    assert default.ok, [issue.model_dump() for issue in default.errors]
    default_text = "\n".join(docx_text(default_data or b""))
    assert "Smith et al." in default_text
    assert "2024" in default_text
    assert "References" in default_text
    assert "[1]" not in default_text


def test_png_jpeg_and_pdf_figures_reach_media(tmp_path: Path) -> None:
    prepared = sample(tmp_path)
    prepared.sources["sections/introduction.tex"] = (
        "\\includegraphics{figures/result.png}\n\\includegraphics{figures/result.jpg}\n\\includegraphics{figures/result.pdf}\n"
    )
    result, data = export(prepared, timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert result.figure_converter == "pdftocairo"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
    assert len(media) == 3


def test_report_covers_dropped_content_math_algorithm_references_and_trim(tmp_path: Path) -> None:
    body = (
        "\\unknownbox{very distinctive vanished words}\n"
        "$\\unknownmath{x}$\n"
        "\\begin{algorithm}\\caption{Test algorithm}\n\\STATE step\n\\end{algorithm}\n"
        "\\begin{enumerate}\\item\\label{item:one} First item\\end{enumerate}\n"
        "\\ref{item:one} \\pageref{item:one} \\ref{missing-label}\n"
        "\\includegraphics[trim=1 2 3 4]{figures/result.png}\n"
    )
    prepared = sample(tmp_path, style_body=body)
    result, data = export(prepared, timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert data is not None
    codes = {issue.code for issue in result.warnings}
    assert {"command_skipped", "math_as_tex", "environment_as_source", "reference_unresolved", "page_reference", "figure_option_ignored"} <= codes
    for code in ("command_skipped", "math_as_tex", "environment_as_source", "reference_unresolved", "page_reference", "figure_option_ignored"):
        issue = next(issue for issue in result.warnings if issue.code == code)
        assert issue.file == "papers/W0001/sections/introduction.tex"
        assert issue.line is not None


def test_caption_styles_are_upright_and_centred_in_a_real_export(tmp_path: Path) -> None:
    result, data = export(sample(tmp_path), timeout_s=60)
    assert result.ok
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read("word/styles.xml"))
    for style_id in ("ImageCaption", "TableCaption"):
        style = next(s for s in root.iter(f"{{{W}}}style") if s.get(f"{{{W}}}styleId") == style_id)
        assert style.find(f"{{{W}}}pPr/{{{W}}}jc").get(f"{{{W}}}val") == "center"
        assert style.find(f"{{{W}}}rPr/{{{W}}}i").get(f"{{{W}}}val") == "0"


def test_structures_arrive_in_word_with_their_numbers(tmp_path: Path) -> None:
    body = (
        "\\begin{equation}\\begin{split} a &= b \\\\ &= c \\end{split}\\end{equation}\n"
        "\\[ q = 1 \\tag{Q} \\]\n"
        "\\resizebox{\\textwidth}{!}{\\begin{tabular}{cc}\\cmidrule(lr){1-2} Alpha & Beta\\end{tabular}}\n"
        "\\begin{figure}\\begin{subfigure}{.5\\linewidth}\\includegraphics{figures/result.png}\\caption{left part}"
        "\\label{fig:a}\\end{subfigure}\\caption{Both parts}\\end{figure}\n"
        "\\begin{figure}\\includegraphics{figures/result.png}\\caption{First plot}\\label{fig:one}"
        "\\includegraphics{figures/result.png}\\caption{Second plot}\\label{图:二}\\end{figure}\n"
        "编号 \\ref{fig:a}；\\ref{fig:one}；\\ref{图:二}；附录 \\ref{app:supp}。\n"
    )
    result, data = export(sample(tmp_path, style_body=body), timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    document, _, paragraphs, _ = unpacked(data)
    text = "\n".join(paragraphs).replace("\xa0", " ")
    assert "编号 1a；2；3；附录 A。" in text
    for expected in ("First plot", "Second plot", "left part", "Alpha", "Beta", "(Q)"):
        assert expected in text
    assert "1-2" not in text and "(2)" not in text and "??" not in text
    root = ElementTree.fromstring(document.encode())
    anchors = {node.get(f"{{{W}}}anchor") for node in root.iter(f"{{{W}}}hyperlink")} - {None}
    bookmarks = {node.get(f"{{{W}}}name") for node in root.iter(f"{{{W}}}bookmarkStart")}
    assert len(anchors) >= 4 and anchors <= bookmarks
    assert not [w for w in result.warnings if w.code in ("text_missing", "command_skipped", "reference_unresolved")]


def test_a_custom_csl_is_used_by_pandoc(tmp_path: Path) -> None:
    style = tmp_path / "own.csl"
    style.write_text(
        '<?xml version="1.0"?><style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">'
        "<info><title>own</title><id>own</id><updated>2026-01-01T00:00:00+00:00</updated></info>"
        '<citation><layout><text value="OWNCITE"/></layout></citation>'
        '<bibliography><layout><text value="OWNENTRY "/><text variable="title"/></layout></bibliography></style>',
        encoding="utf-8",
    )
    result, data = export(sample(tmp_path), csl=str(style), timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert result.csl == "custom"
    text = "\n".join(docx_text(data))
    assert "OWNCITE" in text and "OWNENTRY 中文文献示例" in text


def test_chinese_sample_prints_exact_reference_numbers(tmp_path: Path) -> None:
    prepared = sample(tmp_path)
    prepared.sources["sections/introduction.tex"] += "详见附录~\\ref{app:supp}。\n"
    result, data = export(prepared, timeout_s=60)
    assert result.ok
    text = "\n".join(docx_text(data)).replace("\xa0", " ")
    assert "图 1、表 1、式 (1) 与第 2 节相互对应" in text
    assert "详见附录 A。" in text


M = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def converted(tmp_path: Path, body: str) -> tuple[list, str, ElementTree.Element]:
    result, data = export(sample(tmp_path, language="en", style_body=body), timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert data is not None
    root = ElementTree.fromstring(unpacked(data)[0].encode())
    return result.warnings, "\n".join(docx_text(data)).replace("\xa0", " "), root


def warned(warnings: list, *codes: str) -> list:
    return [(w.code, w.detail, w.token) for w in warnings if w.code in codes]


def test_boxes_and_references_keep_formulas(tmp_path: Path) -> None:
    body = (
        "\\begin{equation} f=\\begin{cases} 1 & \\mbox{if } x>0\\end{cases}\\end{equation}\n"
        "\\[ \\fbox{$E=mc^2$} \\]\n"
        "\\begin{equation}\\label{eq:k} k \\end{equation}\n\\[ a \\overset{\\eqref{eq:k}}{=} b \\]\n"
    )
    warnings, _, root = converted(tmp_path, body)
    assert not warned(warnings, "math_as_tex", "command_skipped", "text_missing")
    normal = [
        "".join(t.text or "" for t in run.iter(f"{{{M}}}t"))
        for run in root.iter(f"{{{M}}}r")
        if (props := run.find(f"{{{M}}}rPr")) is not None
        and (props.find(f"{{{M}}}nor") is not None or props.find(f"{{{M}}}sty") is not None)
    ]
    assert any(text.startswith("if") for text in normal), normal


def test_a_font_switch_stays_inside_its_box(tmp_path: Path) -> None:
    body = (
        "\\fbox{\\bfseries Bold inside} normal outside \\makebox[2cm]{\\itshape it} plain.\n\n"
        "\\resizebox{\\linewidth}{!}{\\begin{tabular}{lS[table-format=2.1]} left & 12.5\\\\ low & 3.0\\end{tabular}}\n"
    )
    warnings, text, root = converted(tmp_path, body)
    assert not warned(warnings, "command_skipped", "text_missing")
    assert "\nleft\n12.5\nlow\n3.0" in text
    for run in root.iter(f"{{{W}}}r"):
        words = "".join(t.text or "" for t in run.iter(f"{{{W}}}t"))
        if "normal" in words or "plain" in words:
            assert run.find(f"{{{W}}}rPr/{{{W}}}b") is None and run.find(f"{{{W}}}rPr/{{{W}}}i") is None


def test_subequations_and_side_by_side_captions(tmp_path: Path) -> None:
    png = "\\includegraphics{figures/result.png}"
    body = (
        "\\begin{subequations}\\label{eq:sys}\\begin{align} a&=b\\label{eq:a}\\\\ c&=d\\end{align}\\end{subequations}\n"
        "\\begin{figure}\\begin{minipage}{.5\\linewidth}" + png + "\\caption[s]{Left mini}\\end{minipage}\\hfill"
        "\\begin{minipage}{.5\\linewidth}" + png + "\\caption{Right mini}\\end{minipage}\\end{figure}\n"
        "\\begin{table}\\caption{Two tables}\\label{tab:two}"
        "\\begin{subtable}[t]{.5\\linewidth}\\begin{tabular}{l}one\\end{tabular}\\caption{sub one}\\label{t:a}\\end{subtable}"
        "\\begin{subtable}[t]{.5\\linewidth}\\begin{tabular}{l}two\\end{tabular}\\caption{sub two}\\end{subtable}"
        "\\end{table}\nSee \\ref{t:a}.\n"
    )
    warnings, text, _ = converted(tmp_path, body)
    assert not warned(warnings, "math_as_tex", "text_missing", "reference_unresolved"), text
    for expected in ("Figure 1: Left mini", "Figure 2: Right mini", "(a) sub one", "(b) sub two", "(1a)", "See 1a."):
        assert expected in text
    assert text.count("Table 1: Two tables") == 1, text


def test_ordinary_latex_raises_no_missing_text(tmp_path: Path) -> None:
    body = (
        "G\\\"odel and M\\\"uller wrote a r\\'esum\\'e, \\textbf{bold}ly and \\emph{A}nother pre\\textbf{fix} "
        "with hy\\-phen\\-ation and Gödel typed, Fran\\c{c}ois {\\color{red}painted red words}.\n"
        "\\begin{description}\\item[Term] definition follows here\\end{description}\n"
        "\\begin{figure}\\includegraphics{figures/result.png}\\caption[short form]{Long caption words}\\end{figure}\n"
        "\\begin{table}\\begin{tabular}{ll}\\specialrule{1pt}{2pt}{3pt}\\rowcolor{gray} aa & "
        "\\cellcolor[gray]{0.9} bb\\\\\\addlinespace[2pt] cc & dd\\end{tabular}\\end{table}\n"
    )
    warnings, text, _ = converted(tmp_path / "clean", body)
    assert not warned(warnings, "text_missing"), text
    warnings, _, _ = converted(tmp_path / "lost", body + "\n\\unknownbox{very distinctive vanished words}\n")
    assert [token for _, _, token in warned(warnings, "command_skipped", "text_missing")][-1:] == ["\\unknownbox{very distinctive vanished words}"]


def test_display_formula_shown_as_tex_has_file_and_line(tmp_path: Path) -> None:
    # pandoc re-breaks a one-line display in its log
    formula = "\\begin{equation} a = \\unknownmath{x} \\end{equation}"
    warnings, _, _ = converted(tmp_path, "Text.\n\n" + formula + "\nMore.\n\n\n" + formula + "\n")
    places = [(w.file, w.line) for w in warnings if w.code == "math_as_tex"]
    assert all(file and file.endswith("sections/introduction.tex") for file, _ in places), places
    assert [line for _, line in places] == [3, 7]


def test_reference_styles_are_in_schema_order_with_black_headings(tmp_path: Path) -> None:
    result, data = export(sample(tmp_path, language="en", style_body="\\paragraph{Run in} text.\n"), timeout_s=60)
    assert result.ok and data is not None
    root = ElementTree.fromstring(unpacked(data)[1].encode())
    orders = dict(worddoc._ORDER)
    orders["style"] = (
        "name aliases basedOn next link autoRedefine hidden uiPriority semiHidden unhideWhenUsed qFormat locked "
        "personal personalCompose personalReply rsid pPr rPr tblPr trPr tcPr tblStylePr"
    )
    styles = {}
    for style in root.iter(f"{{{W}}}style"):
        styles[style.get(f"{{{W}}}styleId")] = style
        for tag, names in orders.items():
            rank = {name: n for n, name in enumerate(names.split())}
            for element in style.iter(f"{{{W}}}{tag}"):
                found = [rank[c.tag.split("}")[1]] for c in element if c.tag.split("}")[1] in rank]
                assert found == sorted(found), (style.get(f"{{{W}}}styleId"), tag)
    assert styles["Table"].find(f"{{{W}}}trPr/{{{W}}}cantSplit") is not None
    heading = styles["Heading4"].find(f"{{{W}}}rPr")
    assert heading.find(f"{{{W}}}color").attrib == {f"{{{W}}}val": "000000"}
    assert heading.find(f"{{{W}}}rFonts").get(f"{{{W}}}eastAsia") == "黑体"
    assert heading.find(f"{{{W}}}i").get(f"{{{W}}}val") == "0"


IMG = "\\includegraphics[width=\\linewidth]{figures/result.png}"


def large_png() -> bytes:
    """Wider than the page, so that a half-width float shows in the size of the picture."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\0" + b"\x80" * 2000) * 500
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 2000, 500, 8, 0, 0, 0, 0))
    return b"\x89PNG\r\n\x1a\n" + header + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def exported(tmp_path: Path, body: str, **options: object) -> tuple[list, str, str, bytes]:
    prepared = sample(tmp_path, language="en", style_body=body)
    prepared.figure_data["figures/result.png"] = large_png()
    result, data = export(prepared, timeout_s=60, **options)
    assert result.ok and data is not None, [issue.model_dump() for issue in result.errors]
    return result.warnings, "\n".join(docx_text(data)).replace("\xa0", " "), unpacked(data)[0], data


# the text is 345 pt of TeX wide in the PDF of the test template and 9072 twips (16.0 cm) in Word
WIDER = 9072 / 20 / (345 * 72 / 72.27)


def shape(document: str) -> tuple[list[str], int]:
    """The widths of the pictures and the number of table columns."""
    return re.findall(r'<wp:extent cx="(\d+)"', document), document.count("<w:gridCol")


def bookmarked(document: str, label: str) -> bool:
    return f'w:anchor="{label}"' in document and re.search(rf'<w:bookmarkStart[^>]*w:name="{label}"', document) is not None


@pytest.mark.parametrize(
    ("placement", "before", "label"),
    [("", "", ""), ("[b]", "", ""), ("[b][3cm][c]", "\\centering\n", ""), ("", "\\centering\n", "\\label{fig:sub}")],
)
def test_pictures_in_subfigures_stay(tmp_path: Path, placement: str, before: str, label: str) -> None:
    def part(title: str, mark: str) -> str:
        return (
            f"\\begin{{subfigure}}{placement}{{0.4\\textwidth}}\n{before}{IMG}\n"
            f"\\caption{{{title}}}{mark}\n\\end{{subfigure}}\n"
        )

    body = "\\begin{figure}\n" + part("Sub one", label) + part("Sub two", "") + "\\caption{Both}\\end{figure}\n"
    warnings, text, document, _ = exported(tmp_path, body + ("See \\ref{fig:sub}.\n" if label else ""))
    assert document.count("<w:drawing") == 2
    assert not warned(warnings, "command_skipped", "text_missing", "figure_missing")
    if label:
        assert "See 1a." in text and bookmarked(document, "fig:sub")


@pytest.mark.parametrize(
    "parts",
    [
        "\\begin{subfigure}{3cm}\\includegraphics{figures/result.png}\\caption{Left}\\label{a}\\end{subfigure}\\begin{subfigure}{3cm}\\includegraphics{figures/result.png}\\caption{Right}\\label{b}\\end{subfigure}",
        "\\subfloat[Left\\label{a}]{\\includegraphics{figures/result.png}}\\subfloat[Right\\label{b}]{\\includegraphics{figures/result.png}}",
    ],
    ids=["subfigure", "subfloat"],
)
def test_a_caption_above_the_parts_of_a_figure_stays(tmp_path: Path, parts: str) -> None:
    warnings, words, document, _ = exported(tmp_path, "\\begin{figure}\\caption{All words}\\label{f}" + parts + "\\end{figure}\nSee \\ref{f}, \\ref{a}, \\ref{b}.\n")
    assert [words.count(part) for part in ("Figure 1: All words", "(a) Left", "(b) Right", "See 1, 1a, 1b.")] == [1, 1, 1, 1]
    assert all(document.count(f'w:name="{label}"') == 1 == document.count(f'w:anchor="{label}"') for label in "fab")
    assert not warned(warnings, "text_missing", "reference_unresolved")


def test_links_lead_to_the_part_of_a_table_and_never_nowhere(tmp_path: Path) -> None:
    body = (
        "\\begin{table}\\caption{All}\\label{t}\\begin{subtable}{4cm}\\caption{One}\\label{a}\\begin{tabular}{l}x\\end{tabular}\\end{subtable}"
        "\\begin{subtable}{4cm}\\caption{Two}\\begin{tabular}{l}y\\end{tabular}\\label{b}\\end{subtable}\\end{table}\n"
        "\\section{甲}\\label{节 甲}\\begin{enumerate}\\item One\\begin{tasks}\\label{q}\\refstepcounter{equation}\\label{gone}Lost\\end{tasks}\\end{enumerate}\nSee \\ref{b}, \\ref{a}, \\ref{t}, \\ref{gone}, \\ref{节 甲}.\n"
    )
    _, words, document, _ = exported(tmp_path, body)
    assert "See 1b, 1a, 1, 1, 1." in words
    targets, links = set(re.findall(r'<w:bookmarkStart[^>]*w:name="([^"]*)"', document)), re.findall(r'w:anchor="([^"]*)"', document)
    assert set(links) <= targets and {"a", "b", "t"} < set(links)
    places = [document.index(what) for what in ('w:name="a"', "(a) One", 'w:name="b"', "(b) Two")]
    assert places == sorted(places)


@pytest.mark.parametrize(
    "figure",
    [
        "\\begin{figure}\\centering " + IMG + "\\caption{One}\\label{fig:a}\\end{figure}",
        "\\begin{figure}\\label{fig:a}\n\\centering " + IMG + "\n\\caption{One}\n\\end{figure}",
        "\\begin{figure}\n" + IMG + "\n\\caption{One}\n\\label{fig:a}\n\\end{figure}",
    ],
)
def test_a_label_does_not_narrow_its_figure(tmp_path: Path, figure: str) -> None:
    plain = exported(tmp_path / "plain", "\\section{A}\\begin{figure}\\centering " + IMG + "\\caption{One}\\end{figure}\n")[2]
    document = exported(tmp_path / "labelled", "\\section{A}" + figure + "\nSee \\ref{fig:a}.\n")[2]
    assert shape(document) == shape(plain)
    assert bookmarked(document, "fig:a")


@pytest.mark.parametrize(
    "body",
    [
        "\\begin{figure}" + IMG + "\\caption{One}\\label{fig:a}\n" + IMG + "\\caption{Two}\\label{fig:b}\\end{figure}",
        "\\begin{figure}\\begin{minipage}{.5\\linewidth}" + IMG + "\\caption{One}\\label{fig:a}\\end{minipage}"
        "\\begin{minipage}{.5\\linewidth}" + IMG + "\\caption{Two}\\label{fig:b}\\end{minipage}\\end{figure}",
    ],
)
def test_each_label_of_a_split_figure_keeps_full_width(tmp_path: Path, body: str) -> None:
    document = exported(tmp_path, body + "\nSee \\ref{fig:a} and \\ref{fig:b}.\n")[2]
    widths, columns = shape(document)
    assert len(widths) == 2 and len(set(widths)) == 1 and columns == 0
    assert bookmarked(document, "fig:a") and bookmarked(document, "fig:b")


@pytest.mark.parametrize(
    "command",
    "centering noindent quad hspace{1em} vspace{2pt} medskip smallskip bigskip newpage indent".split(),
)
@pytest.mark.parametrize(
    "box",
    [
        "\\fbox{Kept boxed words here}",
        "\\fbox{\\parbox{3cm}{Kept boxed words here}}",
        "\\fbox{\\begin{minipage}{3cm}Kept boxed words here\\end{minipage}}",
        " \\makebox[3cm][c]{Kept boxed words here}",
    ],
)
def test_a_box_after_a_layout_command_keeps_its_words(tmp_path: Path, command: str, box: str) -> None:
    text = exported(tmp_path, f"A.\n\n\\{command}{box}\n")[1]
    assert "Kept boxed words here" in text


@pytest.mark.parametrize("above", [True, False])
def test_a_resized_table_after_centering_stays(tmp_path: Path, above: bool) -> None:
    table = "\\resizebox{\\textwidth}{!}{\\begin{tabular}{ll}alpha & beta\\\\ gamma & delta\\end{tabular}}"
    caption = "\\caption{Cap words}\\label{t}"
    inner = caption + "\\centering" + table if above else "\\centering" + table + caption
    warnings, text, document, _ = exported(tmp_path, "\\begin{table}" + inner + "\\end{table}\n")
    assert document.count("<w:tbl>") == 1
    for words in ("alpha", "beta", "gamma", "delta", "Table 1: Cap words"):
        assert words in text
    assert not warned(warnings, "text_missing", "command_skipped")


def test_a_boxed_picture_after_centering_stays_and_a_dropped_one_is_reported(tmp_path: Path) -> None:
    warnings, _, document, _ = exported(tmp_path / "boxed", "\\centering\\fbox{" + IMG + "}\n")
    assert document.count("<w:drawing") == 1 and not warned(warnings, "figure_missing")
    body = "\\begin{figure}\\unknownbox{" + IMG + "}\\caption{C}\\end{figure}\n"
    warnings = exported(tmp_path / "dropped", body)[0]
    assert [token for _, _, token in warned(warnings, "figure_missing")] == ["figures/result.png"]


def test_layout_accents_and_numbers_raise_no_missing_text(tmp_path: Path) -> None:
    body = (
        "\\setlength{\\tabcolsep}{3pt}\\renewcommand{\\arraystretch}{1.2}\n\n"
        "\\vspace{2mm}\\vspace{-0.5em}\\hspace{2mm}\n\n"
        "na\\\"{\\i}ve, \\AA ngstr\\\"om M\\\"{u}ller Erd\\H{o}s, \\aa rhus and S\\o ren Gro\\ss mann words.\n\n"
        "\\DeclareMathOperator{\\argmax}{arg\\,max}\n\n\\SIrange{1}{2}{\\kg} and \\num{1e3} here.\n\n"
        "\\parbox[t]{3cm}{boxed paragraph words}\n\n"
        "\\begin{minipage}[t]{0.4\\textwidth}mini words here\\end{minipage}\n"
    )
    warnings = exported(tmp_path / "clean", body)[0]
    assert not warned(warnings, "text_missing")
    warnings = exported(tmp_path / "lost", body + "\n\\unknownbox{very distinctive vanished words}\n")[0]
    assert [token for _, _, token in warned(warnings, "command_skipped", "text_missing")][-1:] == ["\\unknownbox{very distinctive vanished words}"]


def test_an_exported_file_as_template_brings_no_pictures_along(tmp_path: Path) -> None:
    first = exported(tmp_path / "first", IMG + "\n")[3]
    logo = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        'Target="media/logo.png"/></Relationships>'
    )
    template = tmp_path / "template.docx"
    with zipfile.ZipFile(io.BytesIO(first)) as source, zipfile.ZipFile(template, "w") as target:
        for info in source.infolist():
            if info.filename != "word/_rels/header1.xml.rels":
                target.writestr(info, source.read(info))
        target.writestr("word/_rels/header1.xml.rels", logo)
        target.writestr("word/media/logo.png", PNG)
    reference = read_reference_doc(str(template))
    with zipfile.ZipFile(io.BytesIO(reference)) as archive:
        assert [n for n in archive.namelist() if n.startswith("word/media/")] == ["word/media/logo.png"]
        assert "media/rId" not in archive.read("word/_rels/document.xml.rels").decode()
        with zipfile.ZipFile(template) as before:
            assert archive.read("word/styles.xml") == before.read("word/styles.xml")
    second = exported(tmp_path / "second", "Only text.\n", reference_doc=reference)[3]
    with zipfile.ZipFile(io.BytesIO(second)) as archive:
        media = [n for n in archive.namelist() if n.startswith("word/media/")]
        assert media in ([], ["word/media/logo.png"])
        assert "media/rId" not in archive.read("word/_rels/document.xml.rels").decode()


def test_a_box_in_the_text_of_a_formula_keeps_the_formula(tmp_path: Path) -> None:
    body = (
        "\\[ a = \\text{if \\mbox{abc} and \\fbox{more}} \\]\n$\\raisebox{1pt}{\\mbox{deep $y$}}$\n"
        "\\begin{equation} x \\quad \\text{\\mbox{abc}} \\end{equation}\n"
    )
    assert not warned(exported(tmp_path, body)[0], "math_as_tex", "command_skipped")


def test_a_formula_in_the_text_of_a_formula_in_any_spelling(tmp_path: Path) -> None:
    warnings, text, _, _ = exported(tmp_path, "Aa \\(x=\\text{\\(z\\) Bb}\\) cc \\[y=\\text{\\(u\\) Dd}\\] $v=\\text{\\(w\\) Ee}$ ff.\n")
    assert all(word in text for word in ("Aa", "Bb", "cc", "Dd", "Ee", "ff")) and not warned(warnings, *ALL_LOST)


@pytest.mark.parametrize(
    ("environment", "labels"),
    [("itemize", ["(RQ1)", "(RQ2)"]), ("enumerate", ["(a)", "(b)"])],
)
def test_the_label_of_an_item_is_in_its_paragraph(tmp_path: Path, environment: str, labels: list[str]) -> None:
    body = (
        f"\\begin{{{environment}}}\\item[{labels[0]}] First one.\\item[{labels[1]}] Second one.\\end{{{environment}}}\n"
        "\\begin{description}\\item[Precision] is measured.\\end{description}\n"
    )
    warnings, text, _, _ = exported(tmp_path, body)
    lines = text.splitlines()
    assert f"{labels[0]} First one." in lines and f"{labels[1]} Second one." in lines
    assert "Precision" in text
    assert not warned(warnings, "text_missing")


def test_an_environment_begun_in_an_undecided_branch_ends_with_its_group(tmp_path: Path) -> None:
    warnings, text, _, _ = exported(
        tmp_path,
        "{\\ifnum\\value{page}>3 \\begin{center}\\fi one} two\n\n\\bgroup\\ifnum\\value{page}>3 \\begin{quote}\\fi three\\egroup\n",
    )
    assert all(word in text for word in ("one", "two", "three"))
    assert len(warned(warnings, "condition_undecided")) == 2


def test_horizontal_space_keeps_words_apart(tmp_path: Path) -> None:
    body = (
        "\\textbf{Complexity.}\\quad The cost.\n\n$x$,\\qquad where.\n\nOne\\hspace{1em}Two, "
        "Three\\enspace Four.\n\nFi\\hspace{-1em}ve.\n"
    )
    warnings, text, _, _ = exported(tmp_path, body)
    spaced = re.sub(r"\s+", " ", text)
    for expected in ("Complexity. The cost", ", where", "One Two", "Three Four", "Five"):
        assert expected in spaced
    assert not warned(warnings, "text_missing")


def test_a_longtable_is_numbered_between_the_other_tables(tmp_path: Path) -> None:
    inner = "\\begin{tabular}{ll}a&b\\end{tabular}"
    body = (
        "\\begin{table}\\caption{First}" + inner + "\\end{table}\n"
        "\\begin{longtable}{lp{6cm}}\\caption{Long}\\label{lt}\\\\\n\\hline Name & Notes\\\\\n\\endfirsthead\n"
        "\\hline Name & Notes\\\\\n\\endhead\n\\multicolumn{2}{r}{Carried over}\\\\\n\\endfoot\n\\hline\n\\endlastfoot\n"
        "alpha & beta\\\\\n\\end{longtable}\n"
        "\\begin{longtable*}{ll}\\caption*{Unnumbered title}\\\\ gamma&delta\\end{longtable*}\n"
        "\\begin{longtable}{ll}epsilon&zeta\\end{longtable}\n"
        "\\begin{table}\\caption{Third}\\label{t3}" + inner + "\\end{table}\n"
        "See Table \\ref{t3} and Table \\ref{lt}.\n"
    )
    warnings, text, document, _ = exported(tmp_path, body)
    spaced = text.replace("\xa0", " ")
    for expected in ("Table 1: First", "Table 2: Long", "Table 4: Third", "See Table 4 and Table 2", "Unnumbered title"):
        assert expected in spaced
    assert spaced.count("Name") == 1 and "Carried over" not in spaced
    assert all(word in spaced for word in ("alpha", "gamma", "delta", "epsilon", "zeta"))
    assert "*" not in spaced
    assert bookmarked(document, "lt") and bookmarked(document, "t3")
    assert not warned(warnings, "command_skipped", "text_missing", "reference_unresolved")


@pytest.mark.parametrize("environment", ["figure", "figure*", "subfigure"])
def test_column_widths_are_read(tmp_path: Path, environment: str) -> None:
    def extents(width: str, folder: str) -> list[str]:
        picture = f"\\includegraphics[width={width}]{{figures/result.png}}"
        if environment == "subfigure":
            picture = "\\begin{subfigure}{\\textwidth}" + picture + "\\caption{S}\\end{subfigure}"
        outer = "figure" if environment == "subfigure" else environment
        document = exported(tmp_path / folder, f"\\begin{{{outer}}}{picture}\\caption{{C}}\\end{{{outer}}}\n")[2]
        return shape(document)[0]

    half = extents("0.5\\linewidth", "a")
    assert half != extents("\\linewidth", "full")
    for n, width in enumerate(["0.5\\columnwidth", "0.5\\hsize", ".5\\textwidth", "0.5 \\linewidth"]):
        assert extents(width, str(n)) == half, width


@pytest.mark.parametrize("option", ["width=\\mylength", "height=0.3\\myheight", "width=\\dimexpr\\linewidth-\\mylength\\relax"])
def test_a_length_nobody_knows_is_reported(tmp_path: Path, option: str) -> None:
    warnings = exported(tmp_path, f"\\includegraphics[{option}]{{figures/result.png}}\n")[0]
    assert [detail for _, detail, _ in warned(warnings, "figure_option_ignored")] == [option]


def test_what_the_pdf_does_not_print_and_grouped_words(tmp_path: Path) -> None:
    body = (
        "\\captionsetup{width=8cm}\n\\begin{comment}\nsecret unprinted remark\n\\end{comment}\n"
        "\\noindent{Kept words} here.\n\n\\centering{Also kept words}\n"
    )
    warnings, text, _, _ = exported(tmp_path, body)
    assert "Kept words here." in text and "Also kept words" in text and "secret" not in text
    assert not warned(warnings, "text_missing", "command_skipped")


def word_grid(table: ElementTree.Element) -> list[list[str]]:
    return [
        [
            "".join(node.text or "" for node in cell.iter(f"{{{W}}}t"))
            for cell in row.findall(f"{{{W}}}tc")
        ]
        for row in table.findall(f"{{{W}}}tr")
    ]


def word_cells(table: ElementTree.Element) -> list[list[ElementTree.Element]]:
    return [row.findall(f"{{{W}}}tc") for row in table.findall(f"{{{W}}}tr")]


def only_table(root: ElementTree.Element) -> ElementTree.Element:
    tables = list(root.iter(f"{{{W}}}tbl"))
    assert len(tables) == 1
    return tables[0]


def test_stacked_headers_and_a_nested_table_keep_the_full_grid(tmp_path: Path) -> None:
    body = (
        "\\begin{table}\\caption{Main results.}\\begin{tabular}{lccc}"
        "Method & \\shortstack{F1\\\\(up)} & "
        "\\begin{tabular}[c]{@{}c@{}}Cost\\\\ (down)\\end{tabular} & Rank\\\\ \\hline "
        "Ours & high & low & first\\\\ Baseline & medium & high & second"
        "\\end{tabular}\\end{table}\n"
    )
    warnings, text, root = converted(tmp_path, body)
    table = only_table(root)
    assert word_grid(table) == [
        ["Method", "F1(up)", "Cost(down)", "Rank"],
        ["Ours", "high", "low", "first"],
        ["Baseline", "medium", "high", "second"],
    ]
    header = word_cells(table)[0]
    assert len(header[1].findall(f".//{{{W}}}br")) == 1
    assert len(header[2].findall(f".//{{{W}}}br")) == 1
    assert text.count("Table 1: Main results.") == 1
    assert not warned(warnings, "text_missing", "command_skipped")


def test_stacked_cell_variants_empty_cells_and_span_wrappers(tmp_path: Path) -> None:
    variants = ["\\makecell", "\\makecell[c]", "\\thead", "\\shortstack", "\\shortstack[l]"]
    for n, command in enumerate(variants):
        body = (
            "\\begin{table}\\caption{C}\\begin{tabular}{lcc}Method & " + command
            + "{F1\\\\(up)} & Rank\\\\ Ours & high & first\\end{tabular}\\end{table}\n"
        )
        warnings, _, root = converted(tmp_path / str(n), body)
        table = only_table(root)
        assert word_grid(table) == [["Method", "F1(up)", "Rank"], ["Ours", "high", "first"]], command
        assert len(word_cells(table)[0][1].findall(f".//{{{W}}}br")) == 1, command
        assert not warned(warnings, "text_missing", "command_skipped"), command

    body = (
        "\\begin{tabular}{lcc}A & \\makecell{} & C\\\\ a & \\makecell[l]{one} & c\\\\"
        "\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "empty", body)
    assert word_grid(only_table(root)) == [["A", "", "C"], ["a", "one", "c"]]
    assert not warned(warnings, "text_missing", "command_skipped")

    body = (
        "\\begin{tabular}{lcc}\\multirow{2}{*}{\\makecell{Group\\\\name}} & A & x\\\\"
        " & B & y\\\\\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "multirow", body)
    table = only_table(root)
    assert word_grid(table) == [["Groupname", "A", "x"], ["", "B", "y"]]
    assert len(word_cells(table)[0][0].findall(f".//{{{W}}}br")) == 1
    assert not warned(warnings, "text_missing", "command_skipped")

    body = (
        "\\begin{tabular}{lcc}Method & \\multicolumn{1}{c}{\\makecell{F1\\\\(up)}} & Rank\\\\"
        "Ours & high & first\\\\\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "multicolumn", body)
    table = only_table(root)
    assert word_grid(table) == [["Method", "F1(up)", "Rank"], ["Ours", "high", "first"]]
    assert len(word_cells(table)[0][1].findall(f".//{{{W}}}br")) == 1
    assert not warned(warnings, "text_missing", "command_skipped")


def test_a_two_column_nested_table_is_flattened_and_reported_once(tmp_path: Path) -> None:
    body = (
        "\\begin{table}\\caption{Main results.}\\begin{tabular}{l}"
        "\\begin{tabular}{cc}A&B\\\\C&D\\end{tabular}"
        "\\end{tabular}\\end{table}\n"
    )
    warnings, text, root = converted(tmp_path, body)
    table = only_table(root)
    assert word_grid(table) == [["A BC D"]]
    assert len(word_cells(table)[0][0].findall(f".//{{{W}}}br")) == 1
    assert text.count("Table 1: Main results.") == 1
    assert warned(warnings, "nested_table_as_text", "environment_as_source") == [("nested_table_as_text", None, "tabular")]
    assert not warned(warnings, "text_missing", "command_skipped")


def test_item_labels_hidden_in_user_macros_reach_their_items(tmp_path: Path) -> None:
    itemize = "\\begin{itemize}%s\\end{itemize}"
    cases = [
        (
            "\\newcommand{\\myitem}[1]{\\item[\\textbf{#1}]}"
            + itemize % "\\myitem{Robustness} matters here.\\myitem{Speed of training} counts too.",
            ["Robustness matters here.", "Speed of training counts too."],
        ),
        (
            "\\newcommand{\\rqitem}[1]{\\item[\\textbf{RQ#1}]}"
            "\\begin{enumerate}\\rqitem{1} Does it work?\\rqitem{2} Why so?\\end{enumerate}",
            ["RQ1 Does it work?", "RQ2 Why so?"],
        ),
        (
            "\\newcommand{\\pro}{\\item[$+$]}\\newcommand{\\con}{\\item[(con)]}"
            + itemize % "\\pro Good thing.\\con Bad thing.",
            ["+ Good thing.", "(con) Bad thing."],
        ),
        (
            "\\newcommand{\\myitem}[1]{\\item[#1]}"
            "\\begin{description}\\myitem{Robustness} matters here.\\end{description}",
            ["Robustness matters here."],
        ),
        (
            "\\newcommand{\\rqr}[1]{RQ#1}" + itemize % "\\item[\\rqr{1}] Does it work?",
            ["RQ1 Does it work?"],
        ),
        (
            "\\newcommand{\\myitem}[1]{\\item \\textbf{#1}}" + itemize % "\\myitem{Robustness} matters.",
            ["Robustness matters."],
        ),
    ]
    for n, (body, expected) in enumerate(cases):
        warnings, text, _ = converted(tmp_path / str(n), body)
        spaced = re.sub(r"\s+", " ", text)
        for words in expected:
            assert words in spaced, (n, words, spaced)
        assert not warnings, (n, warned(warnings, "text_missing", "command_skipped", "macro_not_expanded"))


def test_commands_between_rows_keep_span_cells_and_count_layout(tmp_path: Path) -> None:
    commands = [
        "\\addlinespace",
        "\\addlinespace[2pt]",
        "\\specialrule{1pt}{2pt}{3pt}",
        "\\noalign{\\smallskip}",
        "\\cdashline{1-3}",
        "\\hdashline",
        "\\morecmidrules",
        "\\rowcolor{gray}",
        "\\rowcolor[HTML]{EFEFEF}[2pt][3pt]",
    ]
    for n, command in enumerate(commands):
        body = (
            "\\begin{tabular}{lcc}A&B&C\\\\ d&e&f\\\\*" + command
            + "\\multicolumn{3}{c}{\\textbf{Group words}}\\\\ g&h&i\\\\\\end{tabular}\n"
        )
        result, data = export(sample(tmp_path / str(n), language="en", style_body=body), timeout_s=60)
        assert result.ok and data is not None
        root = ElementTree.fromstring(unpacked(data)[0].encode())
        table = only_table(root)
        assert word_grid(table) == [["A", "B", "C"], ["d", "e", "f"], ["Group words"], ["g", "h", "i"]], command
        span = word_cells(table)[2][0].find(f"{{{W}}}tcPr/{{{W}}}gridSpan")
        assert span is not None and span.get(f"{{{W}}}val") == "3", command
        assert not warned(result.warnings, "text_missing"), command
        expected_colours = 1 if command.startswith("\\rowcolor") else 0
        assert len(warned(result.warnings, "command_skipped")) == expected_colours, command
        if not expected_colours:
            assert result.layout_ignored >= 1, command


def test_colour_before_multirow_and_starred_row_delimiters_keep_cells(tmp_path: Path) -> None:
    body = (
        "\\begin{tabular}{lcc}\\cellcolor{gray}\\multirow{2}{*}{Grp} & A & x\\\\*"
        " & B & y\\\\\\end{tabular}\n"
    )
    warnings, text, root = converted(tmp_path, body)
    table = only_table(root)
    assert word_grid(table) == [["Grp", "A", "x"], ["", "B", "y"]]
    assert "*" not in text
    assert len(warned(warnings, "command_skipped")) == 1
    assert not warned(warnings, "text_missing")


def test_rule_widths_do_not_become_missing_text(tmp_path: Path) -> None:
    body = (
        "\\begin{tabular}{lcc}\\toprule[1.5pt] A&B&C\\\\ \\midrule[1pt] d&e&f\\\\"
        "\\addlinespace \\multicolumn{3}{c}{Group words}\\\\ \\bottomrule[1.5pt]\\end{tabular}\n"
    )
    warnings, text, root = converted(tmp_path, body)
    assert word_grid(only_table(root)) == [["A", "B", "C"], ["d", "e", "f"], ["Group words"]]
    assert "1.5" not in text and "1pt" not in text
    assert not warned(warnings, "text_missing", "command_skipped")


def test_sized_tables_symbols_and_horizontal_spaces_are_clean(tmp_path: Path) -> None:
    for n, environment in enumerate(("tabular*", "tabularx")):
        body = "\\begin{" + environment + "}{\\linewidth}{lc}A&B\\\\C&D\\\\\\end{" + environment + "}\n"
        warnings, _, root = converted(tmp_path / str(n), body)
        assert word_grid(only_table(root)) == [["A", "B"], ["C", "D"]]
        assert not warned(warnings, "text_missing", "command_skipped")

    body = "Check \\checkmark, dagger \\dag, double \\ddag, yes \\ding{51}, no \\ding{55}.\n"
    warnings, text, _ = converted(tmp_path / "symbols", body)
    assert "Check ✓, dagger †, double ‡, yes ✓, no ✗." in re.sub(r"\s+", " ", text)
    assert not warned(warnings, "text_missing", "command_skipped")

    body = (
        "\\newcommand{\\gap}[1]{\\hspace{#1}}\n"
        "one\\gap{1em}two \\hskip 1em three \\hphantom{hidden}four \\thinspace five\n"
    )
    warnings, text, _ = converted(tmp_path / "spaces", body)
    spaced = re.sub(r"\s+", " ", text)
    assert "one two three four five" in spaced
    assert "hidden" not in spaced
    assert not warned(warnings, "text_missing", "command_skipped")


def test_document_defined_stacked_commands_keep_their_own_meaning(tmp_path: Path) -> None:
    cases = [
        ("\\newcommand\\thead[1]{\\textbf{#1}}", "\\thead{Aaa}", "Aaa"),
        ("\\newcommand{\\thead}[1]{\\textbf{#1}}", "\\thead{Aaa}", "Aaa"),
        ("\\newcommand{\\thead}[2]{#1 and #2}", "\\thead{Aaa}{Bbb}", "Aaa and Bbb"),
    ]
    for n, (definition, use, expected) in enumerate(cases):
        body = definition + "\n\\begin{tabular}{l}" + use + "\\end{tabular}\n"
        warnings, _, root = converted(tmp_path / str(n), body)
        assert word_grid(only_table(root)) == [[expected]]
        assert not warned(warnings, "text_missing", "command_skipped", "macro_not_expanded")

    body = (
        "\\newcommand{\\thead}[1]{\\textbf{\\makecell{#1}}}\n"
        "\\begin{tabular}{l}\\thead{Aaa\\\\Bbb}\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "structural", body)
    cell = word_cells(only_table(root))[0][0]
    assert word_grid(only_table(root)) == [["AaaBbb"]]
    assert len(cell.findall(f".//{{{W}}}br")) == 1
    assert cell.find(f".//{{{W}}}b") is not None
    assert not warned(warnings, "text_missing", "command_skipped", "macro_not_expanded")


def test_document_defined_symbol_commands_keep_their_own_meaning(tmp_path: Path) -> None:
    cases = [
        ("\\newcommand{\\checkmark}{yesyes}", "\\checkmark", "yesyes"),
        ("\\providecommand\\checkmark{\\ding{51}}", "\\checkmark", "✓"),
        ("\\renewcommand{\\dag}{daggg}", "\\dag", "daggg"),
    ]
    for n, (definition, use, expected) in enumerate(cases):
        warnings, text, _ = converted(tmp_path / str(n), definition + "\n" + use + "\n")
        assert expected in re.sub(r"\s+", " ", text)
        assert not warned(warnings, "text_missing", "command_skipped", "macro_not_expanded")


def test_table_layout_macros_expand_and_keep_the_full_grid(tmp_path: Path) -> None:
    cases = [
        ("\\newcommand{\\gr}{\\rowcolor{gray}}", "\\gr", 1),
        ("\\newcommand{\\gp}{\\addlinespace[2pt]}", "\\gp", 0),
    ]
    for n, (definition, use, colour_warnings) in enumerate(cases):
        body = (
            definition + "\n\\begin{tabular}{lcc}A&B&C\\\\ d&e&f\\\\ " + use
            + " \\multicolumn{3}{c}{Group words}\\\\ g&h&i\\\\\\end{tabular}\n"
        )
        warnings, _, root = converted(tmp_path / str(n), body)
        table = only_table(root)
        assert word_grid(table) == [["A", "B", "C"], ["d", "e", "f"], ["Group words"], ["g", "h", "i"]]
        span = word_cells(table)[2][0].find(f"{{{W}}}tcPr/{{{W}}}gridSpan")
        assert span is not None and span.get(f"{{{W}}}val") == "3"
        assert len(warned(warnings, "command_skipped")) == colour_warnings
        assert not warned(warnings, "text_missing", "macro_not_expanded")

    body = (
        "\\newcommand{\\hl}{\\cellcolor{yellow}}\n"
        "\\begin{tabular}{lc}\\hl A&B\\\\ C&D\\\\\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "cell", body)
    assert word_grid(only_table(root)) == [["A", "B"], ["C", "D"]]
    assert len(warned(warnings, "command_skipped")) == 1
    assert not warned(warnings, "text_missing", "macro_not_expanded")


def test_nested_stacked_commands_are_rewritten_recursively(tmp_path: Path) -> None:
    body = (
        "\\begin{tabular}{l}\\makecell{Aaa\\\\\\shortstack{Bbb\\\\Ccc}}\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path, body)
    cell = word_cells(only_table(root))[0][0]
    assert word_grid(only_table(root)) == [["AaaBbbCcc"]]
    assert len(cell.findall(f".//{{{W}}}br")) == 2
    assert not warned(warnings, "text_missing", "command_skipped")


def test_stacked_line_brackets_and_a_leading_star_keep_text(tmp_path: Path) -> None:
    cases = [
        ("\\makecell{Aaa\\\\ {[}ms{]}}", "Aaa[ms]"),
        ("\\makecell{Aaa\\\\ *Bbb}", "Aaa*Bbb"),
    ]
    for n, (cell, expected) in enumerate(cases):
        warnings, _, root = converted(tmp_path / str(n), "\\begin{tabular}{l}" + cell + "\\end{tabular}\n")
        table = only_table(root)
        assert word_grid(table) == [[expected]]
        assert len(word_cells(table)[0][0].findall(f".//{{{W}}}br")) == 1
        assert not warned(warnings, "text_missing", "command_skipped")


def test_structural_definitions_expand_in_redefinition_order(tmp_path: Path) -> None:
    warnings, text, _ = converted(tmp_path / "space", "\\newcommand\\sep{\\quad}\none\\sep two\n")
    assert "one two" in re.sub(r"\s+", " ", text)
    assert not warned(warnings, "text_missing", "macro_not_expanded")

    body = "\\newcommand{\\be}{\\begin{equation}}\\newcommand{\\ee}{\\end{equation}}\\be a=b \\ee\n"
    warnings, text, _ = converted(tmp_path / "equation", body)
    assert "(1)" in text
    assert not warned(warnings, "text_missing", "math_as_tex", "macro_not_expanded")

    body = (
        "\\newcommand\\gr{\\rowcolor{gray}}\n"
        "\\begin{tabular}{lcc}A&B&C\\\\ d&e&f\\\\ \\gr \\multicolumn{3}{c}{Group words}\\\\"
        " g&h&i\\\\\\end{tabular}\n"
    )
    warnings, _, root = converted(tmp_path / "grid", body)
    table = only_table(root)
    assert word_grid(table) == [["A", "B", "C"], ["d", "e", "f"], ["Group words"], ["g", "h", "i"]]
    span = word_cells(table)[2][0].find(f"{{{W}}}tcPr/{{{W}}}gridSpan")
    assert span is not None and span.get(f"{{{W}}}val") == "3"
    assert len(warned(warnings, "command_skipped")) == 1
    assert not warned(warnings, "text_missing", "macro_not_expanded")

    body = "\\newcommand\\mark{\\ding{51}}\\mark \\renewcommand\\mark{\\ding{55}}\\mark\n"
    warnings, text, _ = converted(tmp_path / "redefined", body)
    assert "✓" in text and "✗" in text
    assert not warned(warnings, "text_missing", "command_skipped", "macro_not_expanded")


def tabular(rows: str, spec: str = "lll") -> str:
    return "\\begin{tabular}{" + spec + "}" + rows + "\\end{tabular}"


def floating(rows: str, spec: str = "lll") -> str:
    return "\\begin{table}\\caption{Cap words}" + tabular(rows, spec) + "\\end{table}"


def longtable(rows: str, spec: str = "ll") -> str:
    return "\\begin{longtable}{" + spec + "}" + rows + "\\end{longtable}"


def in_cell(inner: str) -> str:
    return tabular("L&" + inner + "&R\\\\a&b&c")


def all_cells(document: str) -> list[list[str]]:
    out = []
    for table in ElementTree.fromstring(document.encode()).iter(f"{{{W}}}tbl"):
        for row in word_cells(table):
            out.append(
                [
                    "".join(
                        "/" if n.tag == f"{{{W}}}br" else n.text or ""
                        for n in c.iter()
                        if n.tag.endswith("}t") or n.tag == f"{{{W}}}br"
                    ).strip()
                    for c in row
                ]
            )
    return out


NOTHING_LOST = ("text_missing", "command_skipped", "macro_not_expanded", "math_as_tex")
GROUP_ROWS = [["Me", "A", "B"], ["Group words"], ["Oz", "e", "f"]]


def before_group(rule: str) -> str:
    return floating("Me & A & B\\\\ " + rule + " \\multicolumn{3}{c}{Group words}\\\\ Oz & e & f\\\\")


TABLES = {
    "glue in a cell": ("\\newcommand{\\cl}[1]{\\textbf{\\bf#1}\\quad}" + in_cell("\\cl{words}"), [["L", "words", "R"], ["a", "b", "c"]]),
    "glue in thead": ("\\newcommand{\\hd}[1]{\\thead{\\bfseries#1}}" + in_cell("\\hd{Model}"), [["L", "Model", "R"], ["a", "b", "c"]]),
    "nested tabularnewline": (in_cell(tabular("$x$\\tabularnewline $y$", "l")), [["L", "x/y", "R"], ["a", "b", "c"]]),
    "makecell tabularnewline": (in_cell("\\makecell{left words\\tabularnewline right words}"), [["L", "left words/right words", "R"], ["a", "b", "c"]]),
    "nested table in a longtable foot": (
        longtable("Name&Value\\\\\\endhead\n\\bottomrule\n\\multicolumn{2}{l}{\\begin{tabular}{@{}l@{}}\nNote: first words\\\\\nsecond words\n\\end{tabular}}\\\\\n\\endlastfoot\nA&1\\\\\n"),
        [["Name", "Value"], ["A", "1"], ["Note: first words/second words"]],
    ),
    "comment environment in a longtable foot": (
        longtable("Name&Value\\\\\\endhead\n\\bottomrule\n\\begin{comment}\nhidden\n\\end{comment}\n\\multicolumn{2}{l}{Note words}\\\\\n\\endlastfoot\nA&1\\\\\n"),
        [["Name", "Value"], ["A", "1"], ["Note words"]],
    ),
    "minipage in cells": (
        floating("Model & \\begin{minipage}[c]{2cm}\\centering Accuracy\\\\(percent)\\end{minipage} & Cost\\\\ GCN & \\begin{minipage}{2cm}\\centering \\orangeraw{81.5}\\\\(\\orangeraw{0.3})\\end{minipage} & 12\\\\"),
        [["Model", "Accuracy/(percent)", "Cost"], ["GCN", "81.5/(0.3)", "12"]],
    ),
    "minipage outside a float": (in_cell("\\begin{minipage}{2cm}F1\\\\up\\end{minipage}"), [["L", "F1/up", "R"], ["a", "b", "c"]]),
    "center in a cell": (
        tabular("L & \\begin{center}ab\\\\cd\\end{center} & \\begin{flushright}ef\\\\gh\\end{flushright}\\\\", "lp{2cm}p{2cm}"),
        [["L", "ab/cd", "ef/gh"]],
    ),
    "multicolumn and multirow in a nested table": (
        floating("L & " + tabular("\\multirow{2}{*}{Rowhead words}&\\multicolumn{2}{c}{Dataset words}\\\\\\cmidrule[1pt](lr){2-3}&lo&hi\\\\Oz&91&92", "lcc") + "\\\\", "ll"),
        [["L", "Rowhead words Dataset words/lo hi/Oz 91 92"]],
    ),
    "multirow star": (
        floating("Kind&Me&Sc\\\\ \\multirow{2}*{Space}&GAT&high\\\\ &Ours&low\\\\ \\multirow[t]{2}*[2pt]{Two}&GAT&high\\\\ &Ours&low\\\\"),
        [["Kind", "Me", "Sc"], ["Space", "GAT", "high"], ["", "Ours", "low"], ["Two", "GAT", "high"], ["", "Ours", "low"]],
    ),
    "multicolumn specification": (
        floating("Me&A&B\\\\ \\multicolumn{3}{@{}l}{Gr}\\\\ \\multicolumn{3}{@{}l@{}}{Gs}\\\\ \\multicolumn{3}{>{\\bfseries}l}{Gt}\\\\"),
        [["Me", "A", "B"], ["Gr"], ["Gs"], ["Gt"]],
    ),
    "Xhline": (before_group("\\Xhline{1.2pt}"), GROUP_ROWS),
    "Xcline": (before_group("\\Xcline{1-2}{1pt}"), GROUP_ROWS),
    "hhline": (before_group("\\hhline{|=|=|=|}"), GROUP_ROWS),
    "noalign hrule": (before_group("\\noalign{\\hrule height 1pt}"), GROUP_ROWS),
    "thickhline": ("\\newcommand{\\thickhline}{\\noalign{\\hrule height 1pt}}" + before_group("\\thickhline"), GROUP_ROWS),
    "arrayrulecolor": (before_group("\\arrayrulecolor[gray]{0.8}\\hline"), GROUP_ROWS),
    "pagebreak": (before_group("\\pagebreak[2]"), GROUP_ROWS),
    "cmidrule width": (before_group("\\cmidrule[0.5pt](lr){2-3}"), GROUP_ROWS),
    "Xhline at the end": (floating("\\Xhline{1.2pt} Me&A&B\\\\ \\Xhline{1.2pt} Oz&e&f\\\\ \\Xhline{1.2pt}"), [["Me", "A", "B"], ["Oz", "e", "f"]]),
    "noalign before a bracket": (tabular("A&B\\\\\\noalign{\\smallskip}[95\\% CI]&X\\\\C&D", "ll"), [["A", "B"], ["[95% CI]", "X"], ["C", "D"]]),
    "specialrule before a bracket": (tabular("A&B\\\\\\specialrule{1pt}{2pt}{3pt}[Trial]&X\\\\C&D", "ll"), [["A", "B"], ["[Trial]", "X"], ["C", "D"]]),
    "midrule width before a bracket": (tabular("A&B\\\\\\midrule[1pt]\n[95\\% CI]&X\\\\C&D", "ll"), [["A", "B"], ["[95% CI]", "X"], ["C", "D"]]),
    "hline before a bracket": (tabular("A&B\\\\ \\hline [b]&X\\\\C&D", "ll"), [["A", "B"], ["[b]", "X"], ["C", "D"]]),
    "cmidrule before a bracket": (tabular("A&B\\\\\\cmidrule(lr){1-2}[Trial]&X\\\\C&D", "ll"), [["A", "B"], ["[Trial]", "X"], ["C", "D"]]),
    "toprule width before a letter": (tabular("\\toprule[1pt]Name&Value\\\\\\midrule[1pt]Base&X\\\\\\bottomrule", "ll"), [["Name", "Value"], ["Base", "X"]]),
    "stars in a nested table": (in_cell("\\begin{tabular}[c]{@{}c@{}}0.12\\\\ ***\\end{tabular}"), [["L", "0.12/***", "R"], ["a", "b", "c"]]),
    "no empty row before the foot": (longtable("A&B\\\\\\endhead M&N\\\\\\endfoot C&D\\\\[2pt]"), [["A", "B"], ["C", "D"], ["M", "N"]]),
    "verb in a nested table": (in_cell(tabular("Uses \\verb|\\hline| words\\\\two", "l")), [["L", "Uses \\hline words/two", "R"], ["a", "b", "c"]]),
    "own toprule in a nested table": ("\\renewcommand{\\toprule}{Title}" + in_cell(tabular("\\toprule\\\\two", "l")), [["L", "Title/two", "R"], ["a", "b", "c"]]),
    "rare stacked cells": (
        floating("\\rothead{F1\\\\up}&A&B\\\\ \\multirowcell{2}[2pt][l]{F1\\\\up}&A&B\\\\&c&d\\\\ \\pbox[t]{2cm}{F1\\\\up}&g&h\\\\"),
        [["F1/up", "A", "B"], ["F1/up", "A", "B"], ["", "c", "d"], ["F1/up", "g", "h"]],
    ),
    "diagbox": (floating("\\diagbox[width=2cm]{Rows}{Cols}&A&B\\\\ \\backslashbox{Rr}{Cc}&c&d\\\\"), [["Rows \\ Cols", "A", "B"], ["Rr \\ Cc", "c", "d"]]),
}


@pytest.mark.parametrize("name", TABLES)
def test_rows_and_cells_arrive(tmp_path: Path, name: str) -> None:
    body, expected = TABLES[name]
    warnings, _, document, _ = exported(tmp_path, body + "\n")
    assert all_cells(document) == expected
    assert not warned(warnings, *NOTHING_LOST, "environment_as_source")


SEE = "See \\ref{t}."
PARAGRAPHS = {
    "glue in an item": ("\\newcommand{\\rqitem}[1]{\\item\\it#1}\\begin{itemize}\\rqitem{First words}\\end{itemize}", "First words"),
    "glue before a macro": ("\\newcommand{\\nm}{Orange\\quad tool}{\\bf\\nm} here", "Orange tool here"),
    "hskip glue": ("Alpha\\hskip 1em plus 2pt minus 1pt Beta. One\\hskip 2pt plus 1fil two.", "Alpha Beta. One two."),
    "zero space": ("This is\\hspace{0pt} important; word\\hspace{-1pt} next; inter\\hspace{0pt}national.", "This is important; word next; international."),
    "longtable without caption counts": (longtable("A&B\\\\") + "\n" + longtable("\\caption{Later}\\label{t}\\\\C&D\\\\") + SEE, "Table 2: Later", "See 2."),
    "longtable with caption* counts": (longtable("\\caption*{Note}\\\\A&B\\\\") + "\n" + longtable("\\caption{Later}\\label{t}\\\\C&D\\\\") + SEE, "Table 2: Later", "See 2."),
    "second caption of a longtable": (
        longtable("\\caption{Main}\\label{m}\\\\A&B\\\\\\caption[]{Extra}\\\\") + "\n" + longtable("\\caption{Next}\\label{t}\\\\C&D\\\\") + "See \\ref{m} and \\ref{t}.",
        "Table 1: Main", "Table 1: Extra", "Table 2: Next", "See 1 and 2.",
    ),
    "local definition": ("\\newcommand{\\answer}{Yes}{\\renewcommand{\\answer}{No\\quad way}\\answer} \\answer.", "No way Yes."),
    "local definition in an environment": (
        "\\newcommand{\\answer}{Yes\\quad so}\\begin{center}\\renewcommand{\\answer}{Wrong}\\answer\\end{center}Now \\answer.", "Now Yes so.",
    ),
    "inactive definition": ("\\iffalse\\newcommand{\\status}{Estimated\\quad only}\\fi \\providecommand{\\status}{Measured} \\status.", "Measured."),
    "inactive longtable": ("\\iffalse " + longtable("\\caption{Hidden}\\\\A&B\\\\") + "\\fi " + longtable("\\caption{Shown}\\label{t}\\\\C&D\\\\") + SEE, "Table 1: Shown", "See 1."),
    "structure without a word end": ("The \\textbf{micro}{structure} changed. The {micro}{structure} stays.", "The microstructure changed. The microstructure stays."),
    "kernel name": ("\\providecommand{\\dag}{\\ding{55}}A\\dag{} B.", "A† B."),
    "number after centering": ("\\noindent 81.5 words stay.", "81.5 words stay."),
    "table notes": (
        "\\begin{table}\\begin{threeparttable}\\caption{Cap words.}" + tabular("Me\\tnote{a}&F1\\\\", "lc")
        + "\\begin{tablenotes}\\footnotesize\\item[a] Note first.\\end{tablenotes}\\end{threeparttable}\\end{table}",
        "Mea", "a Note first.",
    ),
}


@pytest.mark.parametrize("name", PARAGRAPHS)
def test_words_and_numbers_arrive(tmp_path: Path, name: str) -> None:
    body, *expected = PARAGRAPHS[name]
    warnings, text, _, _ = exported(tmp_path, body + "\n")
    spaced = re.sub(r"\s+", " ", text)
    for words in expected:
        assert words in spaced, (words, spaced)
    assert "Hidden" not in spaced and "Estimated" not in spaced
    assert not warned(warnings, *NOTHING_LOST, "reference_unresolved")


def test_relation_arrow_stays_a_relation(tmp_path: Path) -> None:
    body = "\\newcommand{\\step}[1]{\\quad\\to#1} $x\\step{p}$ \\newcommand{\\intime}[1]{\\quad\\in#1} $x\\intime{t}$\n"
    _, _, document, _ = exported(tmp_path, body)
    assert "→" in document and "∈" in document
    assert "⊤" not in document and "∫" not in document


@pytest.mark.parametrize(
    ("body", "width"),
    [
        ("\\newcommand{\\plotwidth}{0.5\\linewidth}\\includegraphics[width=\\plotwidth]{figures/result.png}", 9072 * 635 / 2),
        ("\\newcommand{\\plotwidth}{2cm}\\includegraphics[width=\\plotwidth]{figures/result.png}", 720_000 * WIDER),
        ("\\includegraphics[width=.5in]{figures/result.png}", 457_200 * WIDER),
        ("\\begin{figure}\\begin{minipage}{5cm}\\includegraphics[width=.5in]{figures/result.png}\\caption{A}\\hfill\\end{minipage}\\quad~\\end{figure}", 457_200 * WIDER),  # the space beside it is none
    ],
)
def test_picture_width(tmp_path: Path, body: str, width: float) -> None:
    warnings, _, document, _ = exported(tmp_path, body + "\n")
    assert [int(x) for x in shape(document)[0]] == [pytest.approx(width, rel=1e-4)]
    assert not warned(warnings, "figure_option_ignored")


@pytest.mark.parametrize(
    ("rows", "lost"),
    [
        ("Name&Value\\\\\\endhead \\multicolumn{2}{l}{Note words: SE in brackets}\\\\\\endfoot \\bottomrule\\endlastfoot A&1\\\\", "Note words SE in brackets"),
        ("Name&Value\\\\\\endfirsthead \\caption{Important}\\label{x}\\\\Name&Value\\\\\\endhead A&1\\\\", "Important"),
    ],
)
def test_what_stands_only_in_a_repeated_part_is_reported(tmp_path: Path, rows: str, lost: str) -> None:
    warnings, _, _, _ = exported(tmp_path, longtable(rows) + "\n")
    assert [detail for _, detail, _ in warned(warnings, "text_missing")] == [lost]


def test_a_flattened_nested_table_has_its_own_message(tmp_path: Path) -> None:
    warnings, _, _, _ = exported(tmp_path, floating(tabular("A&B\\\\C&D", "cc"), "l") + "\n")
    assert warned(warnings, "nested_table_as_text", "environment_as_source") == [("nested_table_as_text", None, "tabular")]
    for language in ("en", "zh-CN"):
        assert "tabular" in t("papers.word.nested_table_as_text", language, token="tabular")


LOST = (*NOTHING_LOST, "environment_as_source", "reference_unresolved")
MIDDLE = lambda words: [["L", words, "R"], ["a", "b", "c"]]  # noqa: E731


def box(inner: str) -> str:
    return in_cell("\\begin{minipage}{3cm}" + inner + "\\end{minipage}")


def nested(rows: str, spec: str = "r") -> str:
    return in_cell(tabular(rows, spec))


GRIDS = {
    "cellcolor before a bracket": (in_cell("\\cellcolor{red!20}[95\\% CI]"), MIDDLE("[95% CI]"), 1),
    "cellcolor model before a bracket": (tabular("\\cellcolor[gray]{0.9}[0.12, 0.30]&x&y\\\\a&b&c"), [["[0.12, 0.30]", "x", "y"], ["a", "b", "c"]], 1),
    "minipage bold": (floating("L&\\begin{minipage}{3cm}\\centering\\textbf{Acc\\\\(\\%)}\\end{minipage}&R\\\\a&b&c"), MIDDLE("Acc/(%)")),
    "minipage group": (box("{\\small A\\\\[2pt]B}\\\\{\\bfseries C\\\\*{\\em D\\\\ *E}}"), MIDDLE("A/B/C/D/*E")),
    "minipage colour": (box("\\textcolor{red}{A\\\\B}"), MIDDLE("A/B")),
    "center bold": (tabular("L&\\begin{center}\\textbf{A\\\\B}\\end{center}&R\\\\a&b&c", "lp{3cm}l"), MIDDLE("A/B")),
    "star after addlinespace": (nested("a\\\\\\addlinespace[2pt]*B"), MIDDLE("a/*B")),
    "stars after addlinespace": (nested("0.5\\\\\\addlinespace[2pt]*** p"), MIDDLE("0.5/*** p")),
    "stars after cmidrule": (nested("a\\\\\\cmidrule(lr){1-1}** B"), MIDDLE("a/** B")),
    "stars in makecell": (in_cell("\\makecell{0.5\\\\***}"), MIDDLE("0.5/**")),
    "stars after a starred row end": (nested("0.5\\\\*** p"), MIDDLE("0.5/** p")),
    "decimal column": (
        floating("Me&\\multicolumn{2}{c}{Value}\\\\\\midrule Oz&3&14\\\\Pz&12&5\\\\Qz&&", "lr@{.}l"),
        [["Me", "Value"], ["Oz", "3.14"], ["Pz", "12.5"], ["Qz", ""]],
    ),
    "plus minus column": (
        tabular("Me&\\multicolumn{2}{c}{Mean}&\\multicolumn{2}{c}{Alt}\\\\Oz&81.5&0.3&70&0.4", "lr@{$\\,\\pm\\,$}lr@{ (}l<{)}"),
        [["Me", "Mean", "Alt"], ["Oz", "81.5" + chr(0x2005) + "±" + chr(0x2005) + "0.3", "70 (0.4)"]],
    ),
    "words between columns": (tabular("low&high&other", "r@{ to }l!{versus}c"), [["low to high versus", "other"]]),
    "at and bang separators join": (tabular("low&high&other", "r@{ to }!{then}l!{versus}c"), [["low to then high versus", "other"]]),
    "percent column": (
        tabular("Me&\\multicolumn{1}{c}{Aa}\\\\Oz&4\\\\Pz&\\multicolumn{1}{r<{\\%}}{5}", "lr<{\\%}"),
        [["Me", "Aa"], ["Oz", "4%"], ["Pz", "5%"]],
    ),
    "a separator that cannot be merged": (
        tabular("H&\\multicolumn{1}{c}{V}&W\\\\\\multicolumn{2}{l}{Group}&5\\\\X&3&14", "lr@{.}l"),
        [["H", "V", "W"], ["Group", "5"], ["X", "3.", "14"]],
    ),
    "interval column": (tabular("\\multirow{2}{*}{A}&0.1&0.3\\\\&0.2&0.4", "l@{\\quad}r@{, }r"), [["A", "0.1, 0.3"], ["", "0.2, 0.4"]]),
    "decimal column in a longtable": (
        longtable("N&\\multicolumn{2}{c}{V}\\\\\\midrule\\endhead\\bottomrule\\multicolumn{3}{l}{Note words}\\\\\\endlastfoot a&3&14\\\\", "lr@{.}l"),
        [["N", "V"], ["a", "3.14"], ["Note words"]],
    ),
    "decimal column in a nested table": (nested("3&14\\\\2&7", "r@{.}l"), MIDDLE("3.14/2.7")),
    "macro redefined in a cell": (
        "\\newcommand{\\m}{N\\quad A}\\newcommand{\\s}[1]{\\renewcommand{\\m}{#1}}" + tabular("\\s{Bb}\\m&x&\\m\\\\\\m&b&c"),
        [["Bb", "x", "N" + chr(0x2003) + "A"], ["N" + chr(0x2003) + "A", "b", "c"]],
    ),
    "empty noalign": (
        tabular("\\toprule\\noalign{}A&B&C\\\\\\midrule\\noalign{}\\multicolumn{3}{l}{Group words}\\\\a&b&c\\\\\\bottomrule\\noalign{}"),
        [["A", "B", "C"], ["Group words"], ["a", "b", "c"]],
    ),
    "pandoc longtable": (
        longtable("\\toprule\\noalign{}\n\\multicolumn{2}{@{}l}{Head words}\\\\\n\\midrule\\noalign{}\n\\endhead\n\\bottomrule\\noalign{}\n\\endlastfoot\n\\multicolumn{2}{@{}l}{%\nGroup words}\\\\\n1&2\\\\\n"),
        [["Head words"], ["Group words"], ["1", "2"]],
    ),
    "penalty in noalign": (
        tabular("A&B\\\\\\noalign{\\penalty-10000 \\vskip 2pt}\\multicolumn{2}{l}{Group one}\\\\\\noalign{\\nobreak}\\multicolumn{2}{l}{Group two}", "ll"),
        [["A", "B"], ["Group one"], ["Group two"]],
    ),
    "inline code in cells": (tabular("\\lstinline|a\\\\hline|&\\lstinline{\\toprule}&\\lstinline|p & q|\\\\a&b&c"), [["a\\\\hline", "\\toprule", "p & q"], ["a", "b", "c"]]),
    "cdashline option": (tabular("A&B&C\\\\\\cdashline{1-2}[1pt/2pt]a&b&c"), [["A", "B", "C"], ["a", "b", "c"]]),
    "cdashline option before a group": (
        tabular("A&B&C\\\\\\cdashline{1-2}[.4pt/1pt]\\multicolumn{3}{l}{Group}\\\\\\cdashline{1-2}[1pt/2pt] [95\\% CI]&b&c"),
        [["A", "B", "C"], ["Group"], ["[95% CI]", "b", "c"]],
    ),
    "a bracket on the line after a nested row end": (nested("a\\\\\n[95\\% CI]"), MIDDLE("a/[95% CI]")),
    "starred caption, then a caption": (longtable("\\caption*{Note}\\\\A&B\\\\\\caption[]{Extra}\\\\"), [["A", "B"], ["Table 1: Extra"]]),
}


@pytest.mark.parametrize("name", GRIDS)
def test_cells_with_a_layout_of_their_own_arrive(tmp_path: Path, name: str) -> None:
    body, expected, *colours = GRIDS[name]
    warnings, _, document, _ = exported(tmp_path, body + "\n")
    plain = [[cell.replace("\xa0", " ") for cell in row] for row in all_cells(document)]
    squeezed = [[re.sub(r"[ \u2004-\u200a]+", " ", cell) for cell in row] for row in plain]
    assert squeezed == [[re.sub(r"[ \u2004-\u200a]+", " ", cell) for cell in row] for row in expected]
    assert len(warned(warnings, *LOST)) == sum(colours)  # the one colour warning


SHOW = "\\newcommand{\\hh}{Global\\quad one}"
TEXTS = {
    "macro that redefines": ("\\newcommand{\\model}{Net\\hspace{2pt}A}\\newcommand{\\setmodel}[1]{\\renewcommand{\\model}{#1}}\\setmodel{Net B}\\model{} words.", "Net B words."),
    "macro that redefines in a group": (SHOW + "\\newcommand{\\w}{\\renewcommand{\\hh}{Local\\quad two}}{\\w\\hh}, \\hh.", "Local two, Global one."),
    "definition in an argument": (SHOW + "\\newcommand{\\q}[1]{\\begin{quote}#1\\end{quote}\\quad}\\q{\\renewcommand{\\hh}{Local\\quad two}\\hh}After \\hh.", "Local two", "After Global one."),
    "definition in a body": ("\\newcommand{\\outera}{\\newcommand{\\inner}{Inner\\quad words}\\inner}\\outera{} and \\inner.", "Inner words and Inner words."),
    "definition closed inside a body": (SHOW + "\\newcommand{\\w}{{\\renewcommand{\\hh}{Local\\quad two}\\hh}, \\hh}\\w.", "Local two, Global one."),
    "definition of a macro in a group of a body": (
        SHOW + "\\newcommand{\\s}{\\renewcommand{\\hh}{Local\\quad two}}\\newcommand{\\w}{{\\s\\hh}, \\hh}\\w.",
        "Local two, Global one.",
    ),
    "definition after one in an argument": (
        SHOW + "\\newcommand{\\q}[1]{#1\\quad}\\newcommand{\\w}{\\q{\\renewcommand{\\hh}{One}}\\renewcommand{\\hh}{Local\\quad two}\\hh}\\w.",
        "Local two.",
    ),
    "iffalse in inline code": ("Use \\lstinline|\\iffalse| to hide text. Important words. Close with \\lstinline|\\fi| here.", "Use \\iffalse to hide text. Important words. Close with \\fi here."),
    "inline code": (
        "A \\lstinline|\\quad x| b \\lstinline[style=a]{\\dag y} c \\mintinline{tex}{\\quad z} d \\mintinline[breaklines]{tex}|\\quad v| e \\Verb+\\quad w+ f \\Verb[fontsize=\\small]|\\dag u| g.",
        "A \\quad x b \\dag y c \\quad z d \\quad v e \\quad w f \\dag u g.",
    ),
    "percent in inline code": ("Mod \\lstinline|a % b| and \\Verb|c % d| end words.", "Mod a % b and c % d end words."),
    "inline code of a macro": ("\\newcommand{\\hh}{\\quad F}Use \\lstinline|\\hh| or \\hh.", "Use \\hh or F."),
    "captionof": (
        "\\begin{minipage}{.5\\linewidth}\\centering\\captionof{table}{One words}\\label{a}" + tabular("a&b&c") + "\\end{minipage}\\begin{table}\\caption{Two words}\\label{b}" + tabular("d&e&f") + "\\end{table}See \\ref{a} and \\ref{b}.",
        "Table 1: One words", "Table 2: Two words", "See 1 and 2.",
    ),
    "captionof in a figure": (
        "\\begin{figure}\\begin{minipage}{.5\\linewidth}\\includegraphics{figures/result.png}\\caption{Fig words}\\label{f}\\end{minipage}\\begin{minipage}{.5\\linewidth}\\captionof{table}{Tab words}\\label{t}" + tabular("a&b&c") + "\\end{minipage}\\end{figure}See \\ref{f} and \\ref{t}.",
        "Figure 1: Fig words", "Table 1: Tab words", "See 1 and 1.",
    ),
    "macro that opens an environment": (
        "\\newcommand{\\bt}{\\begin{table}}\\newcommand{\\et}{\\end{table}}" + SHOW + "\\bt\\renewcommand{\\hh}{Local\\quad two}\\caption{\\hh}" + tabular("\\hh&b&c") + "\\et After \\hh.",
        "Table 1: Local two", "After Global one.",
    ),
    "macro that opens a group": ("\\newcommand{\\bgg}{\\begingroup\\quad}" + SHOW + "\\bgg\\renewcommand{\\hh}{Local\\quad two}\\hh\\endgroup, \\hh.", "Local two, Global one."),
    "hidden table of a newif": (
        "\\newif\\ifanon\\anonfalse\\ifanon\\begin{table}\\caption{Hidden}" + tabular("a&b&c") + "\\end{table}\\fi\\begin{table}\\caption{Shown}\\label{t}" + tabular("a&b&c") + "\\end{table}See \\ref{t}.",
        "Table 1: Shown", "See 1.",
    ),
    "both branches of a newif": ("\\newif\\ifdraft\\ifdraft Hidden words\\else Final words\\fi. \\drafttrue\\ifdraft Draft words\\else Hidden too\\fi. End.", "Final words. Draft words. End."),
    "switches of ifthen and etoolbox": (
        "\\newboolean{anon}\\setboolean{anon}{true}By \\ifthenelse{\\boolean{anon}}{nobody}{Hidden name}. \\newtoggle{long}\\iftoggle{long}{Hidden words}{Short words}. "
        "\\ifdefempty{\\empty}{Empty}{Hidden}.", "By nobody. Short words. Empty.",
    ),
    "a short newif name": ("\\newif\\ifok\\oktrue A\\ifok yes\\fi{} and done.", "Ayes and done."),
    "false entries": (
        "Both and \\emph{sub}{\\itshape way}, \\textcolor{red}{red}{ish}, Oz\\textsubscript{low}, m\\kern2pt n.\n\\section{Heading words}Body text.",
        "Both and subway, redish, Ozlow", "Body text.",
    ),
}


@pytest.mark.parametrize("name", TEXTS)
def test_macros_and_conditions_print_what_latex_prints(tmp_path: Path, name: str) -> None:
    body, *expected = TEXTS[name]
    warnings, text, _, _ = exported(tmp_path, body + "\n")
    spaced = re.sub(r"\s+", " ", text)
    for words in expected:
        assert words in spaced, (words, spaced)
    assert "Hidden" not in spaced
    assert not warned(warnings, *LOST)


def test_math_columns_are_formulas(tmp_path: Path) -> None:
    body = "\\newcolumntype{M}{>{$}c<{$}}" + tabular("Me&\\multicolumn{1}{c}{Aa}&\\text{Bb}\\\\Oz&x_{1}&\\beta_{1}\\\\Pz&&$y$", "l>{$}c<{$}M")
    warnings, _, document, _ = exported(tmp_path, body + "\n")
    assert document.count("<m:oMath>") == 4 and "x_1" not in document
    assert "β" in document
    assert not warned(warnings, *LOST)


def test_array_separators_stay(tmp_path: Path) -> None:
    _, _, document, _ = exported(tmp_path, "$\\begin{array}{r@{\\;\\le\\;}l}a&b\\end{array}$\n")
    assert "≤" in document


def test_a_column_text_that_cannot_be_kept_is_reported_once(tmp_path: Path) -> None:
    body = tabular("A&1\\\\B&2", ">{\\collectcell\\foo}l<{\\bfseries}r")
    warnings, _, document, _ = exported(tmp_path, body + "\n")
    assert all_cells(document) == [["A", "1"], ["B", "2"]]
    assert warned(warnings, *LOST) == [("command_skipped", None, "\\collectcell\\foo")]


WIDTH = "\\newcommand{\\pw}{1cm}"
PICTURE = "\\includegraphics[width=\\pw]{figures/result.png}"


@pytest.mark.parametrize(
    ("body", "widths"),
    [
        (WIDTH + "\\providecommand{\\pw}{2cm}" + PICTURE, [1]),
        (WIDTH + "{\\renewcommand{\\pw}{2cm}}" + PICTURE, [1]),
        (WIDTH + "{\\renewcommand{\\pw}{2cm}" + PICTURE + "}" + PICTURE, [2, 1]),
    ],
)
def test_picture_width_of_the_definition_in_force(tmp_path: Path, body: str, widths: list[int]) -> None:
    _, _, document, _ = exported(tmp_path, body + "\n")
    assert pictures_and_titles(document) == widths


@pytest.mark.parametrize(
    ("foot", "head", "lost"),
    [
        ("注：连续变量以均值表示", "", ["注 连续变量以均值表示"]),
        ("注：变量以均值表示，后续检验见正文", "", ["注 变量以均值表示 后续检验见正文"]),
        ("Note: tests carried out at the end", "", ["Note tests carried out at the end"]),
        ("Note: treatment continued for weeks", "", ["Note treatment continued for weeks"]),
        ("(cont'd)", "Table \\thetable{} (Continuation)", []),
        ("转下页", "续表 \\thetable", []),
        ("未完待续", "表~\\thetable（续）", []),
        ("Carried forward", "\\tablename\\ \\thetable{} -- continued from previous page", []),
        ("Continued on next page", "Table \\thetable{} (cont.)", []),
    ],
)
def test_only_continuation_marks_are_dropped_in_silence(tmp_path: Path, foot: str, head: str, lost: list[str]) -> None:
    def row(words: str) -> str:
        return "\\multicolumn{2}{l}{" + words + "}\\\\" if words else ""

    rows = "\\caption{Cap}\\\\N&V\\\\\\endfirsthead " + row(head) + "N&V\\\\\\endhead " + row(foot) + "\\endfoot\\bottomrule\\endlastfoot a&1\\\\"
    warnings, _, _, _ = exported(tmp_path, longtable(rows) + "\n")
    assert [detail for _, detail, _ in warned(warnings, "text_missing")] == lost


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("The model is trained on\n% old\nthe full set.", "The model is trained on the full set."),
        ("\\begin{itemize}\\item First part\n% old\nsecond part.\\end{itemize}", "First part second part."),
        ("\\begin{table}\\caption{Results on\n% old\nthe test set}\\begin{tabular}{l}a\\end{tabular}\\end{table}", "Table 1: Results on the test set"),
        ("A note\\footnote{A note\n% old\ncontinued.} here.", "A note continued."),
        ("\\textbf{Important:\n% old\nkeep this} and data.", "Important: keep this"),
        ("Trans%\nformer and data%\nset.", "Transformer and dataset."),
    ],
)
def test_comment_lines_keep_their_paragraph(tmp_path: Path, body: str, expected: str) -> None:
    warnings, text, _ = converted(tmp_path, body)
    assert expected in re.sub(r"\s+", " ", text)
    assert not warned(warnings, "text_missing")


@pytest.mark.parametrize(
    ("rows", "spec", "expected"),
    [
        ("\\verb|%d| & integer\\\\x&y", "ll", [["%d", "integer"], ["x", "y"]]),
        ("A & \\bf 81.3 & 0.4\\\\", "lr@{$\\pm$}l", [["A", "81.3±0.4"]]),
        (
            "A&$81.3$&0.4\\\\ \\makecell{Big\\\\model}&79.0&0.2\\\\B&$70.1$&0.5",
            "lr@{$\\pm$}l",
            [["A", "81.3±0.4"], ["Big/model", "79.0±0.2"], ["B", "70.1±0.5"]],
        ),
        ("1&2\\\\ &3\\\\4&5", "r@{[}l@{]}", [["1[2]"], ["[3]"], ["4[5]"]]),
    ],
)
def test_table_cells_survive_code_math_and_stacked_rows(tmp_path: Path, rows: str, spec: str, expected: list) -> None:
    warnings, _, document, _ = exported(tmp_path, tabular(rows, spec))
    assert all_cells(document) == expected
    assert not warned(warnings, "text_missing", "math_as_tex")


def test_subfloat_keeps_its_picture_and_reference(tmp_path: Path) -> None:
    body = "\\begin{figure}\\subfloat[Left\\label{fig:sub}]{" + IMG + "}\\caption{Both}\\end{figure}See \\ref{fig:sub}."
    warnings, text, document, _ = exported(tmp_path, body)
    assert document.count("<w:drawing") == 1
    assert "See 1a." in text
    assert not warned(warnings, "figure_missing", "reference_unresolved")


def test_picture_beside_captionof_has_no_empty_float(tmp_path: Path) -> None:
    picture = "\\begin{minipage}{.45\\linewidth}" + IMG + "\\caption{Plot}\\end{minipage}"
    table = "\\begin{minipage}{.45\\linewidth}\\captionof{table}{Numbers}\\label{tab:n}" + tabular("a&b", "ll") + "\\end{minipage}"
    warnings, text, document, _ = exported(tmp_path, "\\begin{figure}" + picture + table + "\\end{figure}See \\ref{tab:n}.")
    root = ElementTree.fromstring(document.encode())
    assert all(list(t.findall(f"{{{W}}}tr")) for t in root.iter(f"{{{W}}}tbl"))
    assert "Figure 1: Plot" in text and "Table 1: Numbers" in text and "See 1." in text
    assert not warned(warnings, "figure_missing", "reference_unresolved")


def pictures_and_titles(document: str) -> list:
    """The widths of the pictures in cm of the PDF and the numbers of the titles (``Title 1``), in their order."""
    found = re.findall(r'<wp:extent cx="(\d+)"|Title (\d)', re.sub(r'(?:descr|title)="[^"]*"', "", document))
    return [round(int(width) / 360_000 / WIDER, 2) if width else title for width, title in found]


@pytest.mark.parametrize("box", ["\\begin{minipage}[t]{4cm}%s\\end{minipage}", "\\begin{center}%s\\end{center}", "{%s}"])
@pytest.mark.parametrize("above", ["ynn", "nyn", "yny", "yyn"])
def test_each_picture_of_a_float_stays_with_its_title(tmp_path: Path, box: str, above: str) -> None:
    parts = []
    for n, up in enumerate(above, 1):
        picture, title = f"\\includegraphics[width={n}cm]{{figures/result.png}}", f"\\caption{{Title {n}}}"
        parts.append(box % (title + picture if up == "y" else picture + title))
    _, _, document, _ = exported(tmp_path, "\\begin{figure}" + "\\hfill\n".join(parts) + "\\end{figure}\n")
    assert pictures_and_titles(document) == [1, "1", 2, "2", 3, "3"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("%1\\caption{Title 1}%2\\begin{minipage}{4cm}%3\\caption{Title 2}\\end{minipage}", [1, "1", 2, 3, "2"]),
        ("\\caption{Title 1}%1\\hfill\\begin{minipage}{4cm}%2\\caption{Title 2}\\end{minipage}", [1, "1", 2, "2"]),
        ("%1\\caption{Title 1}\\hfill\\begin{minipage}{4cm}%2\\caption{Title 2}\\end{minipage}", [1, "1", 2, "2"]),
        ("\\begin{minipage}{4cm}\\caption{Title 1}%1\\end{minipage}%2\\caption{Title 2}", [1, "1", 2, "2"]),
        ("%1\\caption{Title 1}\\caption*{Title 2}%2\\caption{Title 3}%3\\caption{Title 4}", [1, "1", "2", 2, "3", 3, "4"]),  # one that has no picture
        ("%1\\caption{Title 1}\\caption*{Title 2}%2\\begin{minipage}{4cm}%3\\caption{Title 3}\\end{minipage}", [1, "1", "2", 2, 3, "3"]),
    ],
)
def test_a_picture_beside_the_box_of_a_title(tmp_path: Path, body: str, expected: list) -> None:
    body = re.sub(r"%(\d)", r"\\includegraphics[width=\1cm]{figures/result.png}", body)
    assert pictures_and_titles(exported(tmp_path, "\\begin{figure}" + body + "\\end{figure}\n")[2]) == expected


def test_section_relative_theorem_and_equation_numbers(tmp_path: Path) -> None:
    body = (
        "\\newtheorem{thm}{Theorem}[section]\\counterwithin{equation}{section}\n"
        "\\section{First}\\begin{thm}One.\\end{thm}\\begin{equation}a\\end{equation}\n"
        "\\appendix\\section{App}\\begin{thm}Two.\\end{thm}\\begin{equation}b\\end{equation}\n"
    )
    warnings, text, _ = converted(tmp_path, body)
    for expected in ("Theorem 1.1", "(1.1)", "Theorem A.1", "(A.1)"):
        assert expected in text
    assert not warned(warnings, "command_skipped", "math_as_tex")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("\\begin{description}[noitemsep]\\item[Term] definition stays\\end{description}", "definition stays"),
        ("\\begin{enumerate}[label=H\\arabic*:]\\item First\\item Second\\end{enumerate}", "H2: Second"),
        ("First.\\begin{align}a&=b\\\\\\intertext{Between the rows}c&=d\\end{align}", "Between the rows"),
        ("\\colorbox{yellow}{the best result} stays.", "the best result stays."),
        ("First paragraph.\\vskip 0pt plus 1fil\nSecond paragraph.", "Second paragraph."),
    ],
)
def test_plain_output_for_options_boxes_intertext_and_glue(tmp_path: Path, body: str, expected: str) -> None:
    warnings, text, _ = converted(tmp_path, body)
    assert expected in re.sub(r"\s+", " ", text)
    assert not warned(warnings, "text_missing")


ALL_LOST = (*LOST, "nested_table_as_text", "figure_option_ignored", "pandoc_message", "unit_unknown", "group_not_closed", "condition_undecided")
PARTS = (
    "\\begin{subtable}{.5\\linewidth}\\caption{One}\\label{a}\\begin{tabular}{l}x\\end{tabular}\\end{subtable}\\hfill"
    "\\begin{subtable}{.5\\linewidth}\\caption{Two}\\label{b}\\begin{tabular}{l}y\\end{tabular}\\end{subtable}"
)
# what stands in the source, and the lines Word shows for it ("*": counted by Word)
SHOWN = {
    "numbers within a subsection": (
        "\\newtheorem{prop}{Proposition}[subsection]\\numberwithin{equation}{subsection}\n"
        "\\section{One}\\subsection{Sub}\\begin{prop}\\label{p}Text.\\end{prop}\\begin{equation}\\label{e}a\\end{equation}\\ref{p}, \\eqref{e}",
        ["1One", "1.1Sub", "Proposition 1.1.1 Text.", "a (1.1.1)", "1.1.1, (1.1.1)"],
    ),
    "numbers of a supplement": (
        "\\begin{equation}a\\end{equation}\\setcounter{table}{0}\\renewcommand{\\thetable}{S\\arabic{table}}\\setcounter{equation}{8}\n"
        "\\begin{table}\\caption{Supp.}\\label{s}\\begin{tabular}{l}cell\\end{tabular}\\end{table}\\begin{equation}b\\end{equation}Table \\ref{s}",
        ["a (1)", "Table S1: Supp.", "cell", "b (9)", "Table S1"],
    ),
    "a caption of two paragraphs": (
        "\\begin{table}\\caption{Main words.\n\nMore words.\\par\n\n}\\begin{tabular}{l}cell\\end{tabular}\\end{table}", ["Table 1: Main words./More words.", "cell"],
    ),
    "a box in a caption": (
        "\\begin{longtable}{l}\\caption{Words\\par\\parbox{\\linewidth}{\\footnotesize\\normalfont Note\\\\ two}}\\\\ cell\\end{longtable}",
        ["Table 1: Words/Note/two", "cell"],
    ),
    "captions in boxes": (
        "\\begin{figure}\\parbox{.4\\linewidth}{" + IMG + "\\caption{Left.}}\\hfill\\parbox{.4\\linewidth}{" + IMG + "\\caption{Right.}\\label{r}}\\end{figure}See \\ref{r}.",
        ["Figure 1: Left.", "Figure 2: Right.", "See 2."],
    ),
    "a box in a cell": ("\\begin{tabular}{ll}\\parbox{2cm}{One\\\\two}&b\\\\c&d\\end{tabular}", ["One/two | b", "c | d"]),
    "references to nested items": (
        "\\begin{enumerate}\\item A\\label{a}\\begin{enumerate}\\item B\\label{b}\\begin{enumerate}\\item C\\label{c}\\end{enumerate}\\end{enumerate}"
        "\\item D\\begin{enumerate}\\item E\\label{e}\\end{enumerate}\\end{enumerate}\\ref{a}, \\ref{b}, \\ref{c}, \\ref{e}",
        ["*A", "*B", "*C", "*D", "*E", "1, 1a, 1(a)i, 2a"],
    ),
    "list options": (
        "\\begin{enumerate}[label=(\\roman*), ref=\\roman*]\\item A\\item B\\label{b}\\end{enumerate}\\begin{enumerate}[Step 1:]\\item A\\item B\\label{s}\\end{enumerate}"
        "\\begin{enumerate}[start=3]\\item A\\label{t}\\end{enumerate}\\begin{enumerate}[resume]\\item A\\label{r}\\end{enumerate}\\ref{b}, \\ref{s}, \\ref{t}, \\ref{r}",
        ["*A", "*B", "*Step 1: A", "*Step 2: B", "*A", "*A", "ii, Step 2:, 3, 4"],
    ),
    "a counter set in a list": ("\\begin{enumerate}\\setcounter{enumi}{4}\\item A\\label{a}\\end{enumerate}\\ref{a}", ["*A", "5"]),
    "a list in the line": ("We \\begin{enumerate*}[label=(\\arabic*)]\\item read, \\item write\\label{w}\\end{enumerate*} \\ref{w}.", ["We (1) read, (2) write (2)."]),
    "a heading for the page and one for bookmarks": ("\\section{Loss \\texorpdfstring{$L$}{L2} words}\\label{s}\\nameref{s}", ["1Loss L words", "Loss L words"]),
    "a mark and its note": ("Aa\\footnotemark{} bb.\\footnotetext{Note words.}", ["Aa bb.", "Note words."]),
    "numbered marks": ("Aa\\footnotemark[2] bb\\footnotemark[1].\\footnotetext[1]{One.}\\footnotetext[2]{Two.}", ["Aa bb.", "Two.", "One."]),
    "definitions of xparse": (
        "\\NewDocumentCommand{\\hi}{O{x} m}{\\textbf{#1 #2}}\\NewDocumentCommand\\see{m}{\\ref{#1}}\\section{A}\\label{a}\\hi{b}, \\hi[c]{d}, \\see{a}", ["1A", "x b, c d, 1"],
    ),
    "parts of a figure in its caption": (
        "\\begin{figure}\\begin{subfigure}{.4\\linewidth}" + IMG + "\\caption{Left}\\label{l}\\end{subfigure}\\hfill\\begin{subfigure}{.4\\linewidth}" + IMG
        + "\\caption{Right}\\end{subfigure}\\caption{Main: \\subref{l} left.}\\end{figure}\\ref{l}, \\subref{l}",
        ["(a) Left | (b) Right", "Figure 1: Main: a left.", "1a, a"],
    ),
    "layout in a float and around the text": (
        "\\begin{table}\\renewcommand{\\arraystretch}{1.3}\\setlength{\\tabcolsep}{2pt}\\caption{Cap}\\begin{tabular}{l}cell\\end{tabular}\\end{table}"
        "\\begin{small}\\fontsize{8}{9}\\selectfont Small words\\end{small} \\sffamily here.\\addcontentsline{toc}{section}{Xx}",
        ["Table 1: Cap", "cell", "Small words here."],
    ),
    "a size command after a comment": ("Trans%\n{\\small former} and more.", ["Transformer and more."]),
    "symbols of the text": (
        "a\\textpm b \\textemdash{} \\ding{172} \\ding{183} \\textrightarrow{} c\\texttrademark, \\rlap{d}\\path{e_f}", ["a±b — ① ❷ → c™, de_f"],
    ),
    "names pandoc does not know in formulas": (
        "$\\begin{dcases}a\\\\b\\end{dcases}$ $5\\degree$ $\\hbox{if}\\kern1pt\\textcolor{red}{x}$ $\\small y$ $\\cfrac{c}{d}$", ["ab 5​∘ ifx y cd"],
    ),
    "an address with a percent sign in a cell": ("\\begin{tabular}{l}\\url{ex.org/a%20b}\\\\ \\path|c%d|\\end{tabular}", ["ex.org/a%20b", "c%d"]),
    "words between the rows of a formula": ("\\begin{align}a&=b\\\\\\intertext{so that}c&=d\\label{d}\\end{align}\\eqref{d}", ["a&=b (1)", "so that", "c&=d (2)", "(2)"]),
    "a condition in a macro": (
        "\\newif\\ifanon\\anontrue\\newcommand{\\anon}[2]{\\ifanon #1\\else #2\\fi}\\newif\\ifdraft\\draftfalse\\newcommand{\\dnote}[1]{\\ifdraft (DRAFT: #1)\\fi}"
        "See \\anon{our page}{github.com/author}\\dnote{private}.",
        ["See our page."],
    ),
    "a box of text": (
        "Aa.\n\\begin{minipage}{0.8\\linewidth}\n{\\bfseries Note:} seed 42.\n\\end{minipage}\n\nBb.\\fbox{\\begin{minipage}{3cm}[Hint] cc\\end{minipage}}",
        ["Aa.", "Note: seed 42.", "Bb.", "[Hint] cc"],
    ),
    "numbers that change in the appendix": (
        "\\section{Main}\\begin{table}\\caption{A}\\label{a}\\begin{tabular}{l}x\\end{tabular}\\end{table}\n\\appendix\\numberwithin{table}{section}\\section{More}"
        "\\begin{table}\\caption{B}\\label{b}\\begin{tabular}{l}y\\end{tabular}\\end{table}\\ref{a}, \\ref{b}",
        ["1Main", "Table 1: A", "x", "A More", "Table A.1: B", "y", "1, A.1"],
    ),
    "a counter that only starts again": (
        "\\counterwithin*{equation}{section}\\section{A}\\begin{equation}a\\end{equation}\\section{B}\\begin{equation}b\\label{b}\\end{equation}\\eqref{b}",
        ["1A", "a (1)", "2B", "b (1)", "(1)"],
    ),
    "own column types that are repeated": (
        "\\newcolumntype{C}{>{\\$}r}\\newcolumntype{M}{r@{$\\pm$}l}\\begin{tabular}{l*{2}{C}}a&10&20\\end{tabular}\n\n\\begin{tabular}{l*{2}{M}}b&1&2&3&4\\end{tabular}",
        ["a | $10 | $20", "b | 1±2 | 3±4"],
    ),
    "letters outside of ASCII after a macro": (
        "\\newcommand{\\ours}{\\textsc{Net}\\xspace}看出，\\ours 在多数上最优，\\ours。{\\small%\n注：甲}\\newcommand{\\kr}{\\bfseries}{\\kr évaluation}",
        ["看出，Net 在多数上最优，Net 。注：甲évaluation"],
    ),
    "a float of words between two sentences": (
        "We show it here\n\\begin{figure}\\textbf{User:} hi\\caption{Talk.}\\end{figure}\nand go on.", ["We show it here", "User: hi", "Figure 1: Talk.", "and go on."],
    ),
    "a table that is a picture": ("\\begin{table}\\caption{As picture.}" + IMG + "\\end{table}Aa.", ["Table 1: As picture.", "Aa."]),
    "references to the parts of a figure": (
        "\\begin{figure}\\subfloat[Left\\label{l}]{" + IMG + "}\\subfloat[Right\\label{r}]{" + IMG + "}\\caption{Main}\\end{figure}\\ref{l}, \\subref{r}",
        ["(a) Left | (b) Right", "Figure 1: Main", "1a, (b)"],
    ),
    "a subcaption with its label inside": (
        "\\begin{figure}\\begin{subfigure}{3cm}" + IMG + "\\subcaption{Left\\label{l}}\\end{subfigure}\\caption{Main}\\end{figure}\\ref{l}",
        ["(a) Left", "Figure 1: Main", "1a"],
    ),
    "paragraphs at a line break": ("It ends.\\\\\n\n\\noindent\\textbf{Next}: words.", ["It ends.", "Next: words."]),
    "items": (
        "\\begin{enumerate}\\item One\\label{i}\\end{enumerate}\\autoref{i}\\begin{enumerate}[nolistsep]\\item Two\\end{enumerate}"
        "Aa\\begin{enumerate}[label=\\textbf{RQ\\arabic*:}]\\item Three\\end{enumerate}Bb\\begin{enumerate}[resume*]\\item Four\\end{enumerate}",
        ["*One", "Item 1", "*Two", "Aa", "*RQ1: Three", "Bb", "*RQ2: Four"],
    ),
    "a label form set in the list": (
        "\\begin{enumerate}\\renewcommand{\\labelenumi}{(C\\arabic{enumi})}\\item One\\end{enumerate}Aa\\begin{enumerate}\\item Two\\end{enumerate}",
        ["*(C1) One", "Aa", "*Two"],
    ),
    "headings with a form of their own": (
        "\\renewcommand{\\thesection}{S\\arabic{section}}\\section{A}\\label{a}\\subsection{B}\\label{b}\\ref{a}, \\ref{b}\\setcounter{section}{4}\\section{C}\\label{c}\\ref{c}",
        ["S1 A", "S1.1 B", "S1, S1.1", "S5 C", "S5"],
    ),
    "a theorem number redefined twice": (
        "\\newtheorem{theorem}{Theorem}\\renewcommand{\\thetheorem}{\\arabic{theorem}}\\begin{theorem}a\\end{theorem}"
        "\\renewcommand{\\thetheorem}{A.\\arabic{theorem}}\\begin{theorem}b\\label{b}\\end{theorem}\\ref{b}",
        ["Theorem 1 a", "Theorem A.2 b", "A.2"],
    ),
    "titles of captionof": (
        "\\captionof{table}[Short]{Long one.}\\label{t}\n\nAa \\ref{t}\\begin{figure}" + IMG + "\\captionof{figure}{F}\\captionof{table}{T}\\label{u}"
        "\\begin{tabular}{l}x\\end{tabular}\\end{figure}\\ref{u}",
        ["Table 1: Long one.", "Aa 1", "Figure 1: F", "Table 2: T", "x", "2"],
    ),
    "a mark in a caption": (
        "\\begin{table}\\begin{threeparttable}\\caption{Cap\\tnote{a}}\\begin{tabular}{l}x\\end{tabular}\\begin{tablenotes}\\item[a] note\\end{tablenotes}"
        "\\end{threeparttable}\\end{table}",
        ["Table 1: Capa", "x", "a note"],
    ),
    "fonts without braces in formulas": (
        "\\newcommand{\\Erel}{E_{\\rm rel}}\\newcommand{\\bx}{{\\bf x}}$\\Erel=\\bx$, $\\bf X$, $\\rm const$, $\\smash[b]{z}\\cfrac[l]{1}{2}$, $5\\text{\\textdegree}$, A$^\\S$, B$^{\\P}$",
        ["Erel=x, X, const, z12, 5°, A​§, B​¶"],
    ),
    "tags without parentheses": ("\\begin{equation}a\\tag*{(*)}\\label{a}\\end{equation}", ["a (*)"]),
    "small spaces": ("10\\:000, Fig.\\;3, 0.38\\;[0.2, 0.5], a\\![b]", ["10 000, Fig. 3, 0.38 [0.2, 0.5], a[b]"]),
    "what stands behind a command without arguments": (
        "{\\ttfamily 81.3} {\\normalfont 8} {\\footnotesize * $p$} \\leavevmode{aa} \\protect{bb} {\\sffamily\n[cc]}", ["81.3 8 * p aa bb [cc]"],
    ),
    "a table behind a command without arguments": (
        "\\begin{table}\\caption{X}\\fontsize{8}{9}\\selectfont{\\begin{tabular}{l}cell\\end{tabular}}\\end{table}", ["Table 1: X", "cell"],
    ),
    "row macros": (
        "\\newcommand{\\res}[2]{#1 & #2}\\begin{tabular}{lr@{$\\pm$}l}Ours&\\res{81.3}{0.4}\\\\B&\\res{1}{2}\\end{tabular}", ["Ours | 81.3±0.4", "B | 1±2"],
    ),
    "deviations in a column of numbers": (
        "\\begin{tabular}{lS}a&66.2 \\pm 1.8\\\\b&5.0\\,\\pm\\,1.0\\\\c&$3 \\pm 1$\\end{tabular}", ["a | 66.2 ± 1.8", "b | 5.0 ± 1.0", "c | 3±1"],
    ),
    "cells over too many rows": (
        "\\begin{tabular}{lll}\\multicolumn{2}{c}{\\multirow{5}{*}{Long}}&r1\\\\X&Y&r2\\end{tabular}\n\n\\begin{tabular}{ll}{ \\multirow[t]{3}{*}{Sp} }&1\\\\&2\\\\X&3\\end{tabular}",
        ["Long | r1", "X | Y | r2", "Sp | 1", " | 2", "X | 3"],
    ),
    "paragraphs in a caption": ("\\begin{figure}" + IMG + "\\caption{A\\par B}\\end{figure}", ["Figure 1: A/B"]),
    "inline code with a number sign": ("\\verb|Issue #1 is 100% fixed|, \\verb|a   %   `b`|.", ["Issue #1 is 100% fixed, a % `b`."]),
    "inline code without its end": ("\\lstinline{ab\n\n\\section{Next} cc", ["ab", "1Next", "cc"]),
    "units of siunitx": (
        "\\DeclareSIUnit{\\flop}{FLOP}\\newcommand{\\second}{2nd}\\newcommand{\\rate}{\\giga\\byte\\per\\second}"
        "\\SI{1}{\\watt\\per\\meter\\per\\kelvin}, \\si{\\joule\\per\\kilo\\gram\\per\\kelvin}, \\SI{12}{\\decibel}, \\SI{20}{\\per\\second}, \\qty{8}{\\gibi\\byte}, "
        "\\SI{3}{\\rate}, \\SI{4}{\\tera\\flop\\per\\second}, \\SI{25}{^\\circ C}, \\qtyrange{1}{5}{\\giga\\hertz}, \\unit[7]{m/s}, $\\SI{5}{\\kilo\\gram\\per\\metre\\cubed}$, \\second.",
        ["1 W m−1 K−1, J kg−1 K−1, 12 dB, 20 s−1, 8 GiB, 3 GB s−1, 4 TFLOP s−1, 25 °C, 1 GHz–5 GHz, 7 m/s, 5 kg m−3, 2nd."],
    ),
    "a table of parts, its caption above": (
        "\\begin{table}{\\caption{Main.}\\label{m}}" + PARTS + "\\end{table}\\ref{m}, \\ref{a}, \\ref{b}",
        ["Table 1: Main.", "(a) One", "x", "(b) Two", "y", "1, 1a, 1b"],
    ),
    "a table of parts, its caption below": (
        "\\begin{table}\\centering" + PARTS + "\\caption{Main\\par words.}\\label{m}\\end{table}\\ref{m}, \\ref{a}, \\ref{b}",
        ["(a) One", "x", "(b) Two", "y", "Table 1: Main/words.", "1, 1a, 1b"],
    ),
    "parts of a figure in minipages": (
        "\\begin{figure}\\begin{minipage}{.4\\linewidth}" + IMG + "\\subcaption{Left}\\label{l}\\end{minipage}\\hfill\\begin{minipage}{.4\\linewidth}" + IMG
        + "\\subcaption{Right}\\end{minipage}\\caption{Both.}\\end{figure}\\ref{l}",
        ["(a) Left | (b) Right", "Figure 1: Both.", "1a"],
    ),
    "a colour with a group behind it": (
        "\\newcommand{\\add}[1]{\\color{red}{#1}}We \\add{have added this}. {\\color[rgb]{1,0,0} More} \\textbf{\\color{red}{bold}} $\\color{red}{x}+1$\n\n"
        "\\begin{tabular}{ll}{\\color{red}{5.1}}&\\color{blue}7.2\\end{tabular}",
        ["We have added this. More bold x+1", "5.1 | 7.2"],
    ),
    "a macro as an argument without braces": (
        "\\newcommand{\\vx}{\\mathbf{x}}\\newcommand{\\cD}{\\mathcal{D}}\\newcommand{\\inv}{^{-1}}\\newcommand{\\ours}{Our Model}"
        "$\\hat\\vx$, $\\bar \\vx$, $\\frac\\cD2$, $\\frac{1}\\cD$, $\\sqrt[3]\\cD$, $x_\\cD$, $K\\inv$, $L^\\inv$, \\textbf\\ours.",
        ["x, x, D2, 1D, 3D, xD, K−1, L\u200b−1, Our Model."],
    ),
    "stacked text outside of a table": (
        "\\begin{figure}\\shortstack{" + IMG + "\\\\(a) left}\\shortstack{" + IMG + "\\\\(b) right}\\caption{C}\\end{figure}Text \\shortstack{s\\\\t} end.",
        ["/(a) left/(b) right", "Figure 1: C", "Text s/t end."],
    ),
    "delimiters of mathtools": (
        "\\DeclarePairedDelimiter{\\norm}{\\lVert}{\\rVert}\\DeclarePairedDelimiter\\abs{|}{|}$\\norm{x}+\\norm*{y}+\\abs[\\big]{z}$", ["x+y+z"],
    ),
    "formulas of ensuremath": (
        "\\newcommand{\\Dt}{\\ensuremath{\\mathcal{D}_{\\rm train}}}\\newcommand{\\ind}{\\ensuremath{\\mathbbm{1}}}Use \\Dt{} and \\ind, $\\Dt+\\ind$.",
        ["Use Dtrain and 1, Dtrain+1."],
    ),
    "lengths in a formula": ("\\begin{equation}a\\vspace{2pt}\\setlength{\\arraycolsep}{2pt}\\end{equation}$b\\noindent$", ["a (1)", "b"]),
    "an item without a label in a description": ("\\begin{description}\\item[Hits] one\\item two\\end{description}", ["Hits", "one", "two"]),
    "a bracket behind a note that is off": (
        "\\newcommand{\\jd}[1]{}\\begin{itemize}\\item \\jd{note} [We] do.\\item \\vspace{2pt}[They] do.\\end{itemize}", ["*[We] do.", "*[They] do."],
    ),
    "symbols of textcomp": ("25\\textcelsius, \\textohm, a\\textunderscore b, \\textasciigrave, \\textnumero 5, \\BibTeX.", ["25°C, Ω, a_b, `, №5, BibTeX."]),
    "notes with numbers of their own": (
        "A\\footnote[2]{Aa.} \\begin{tabular}{l}x\\footnotemark\\end{tabular}\\footnotetext[1]{Bb.} C\\tablefootnote{Cc.} D\\footnotemark[1] E\\footnotemark[\\value{footnote}]",
        ["A", "x", "C D E", "Aa.", "Bb.", "Cc.", "Bb.", "Cc."],
    ),
    "row ends with a star": (
        "\\newcommand{\\nl}{\\\\*}\\newcommand{\\sig}{*}One\\\\*two\\\\*[2pt]three\\nl four\\\\\\sig five \\\\ * six \\verb|\\\\*|.\n"
        "\\begin{align*}a&=b\\\\*c&=d\\\\*[2pt]e&=f\\end{align*}$\\begin{cases}a\\\\*b\\end{cases}$ \\begin{tabular}{l}x\\\\*y\\end{tabular}",
        ["One/two/three/four/*five/* six \\\\*.", "a&=bc&=de&=f", "ab", "x", "y"],
    ),
    "a formula with a position": (  # after a space, or in split, LaTeX prints it
        "$\\begin{aligned}[t]a&=1\\end{aligned}$ $\\begin{gathered}[b]c\\\\d\\end{gathered}$ $\\begin{alignedat}[c]{2}x&=y\\end{alignedat}$ "
        "$\\begin{array} [t]{l}p\\\\q\\end{array}$ $\\begin{aligned}[t][0,1]\\end{aligned}$ $\\begin{aligned} [t]u\\end{aligned}$ "
        "$\\begin{split}[t]v\\end{split}$",
        ["a&=1 cd x&=y pq [0,1] [t]u [t]v"],
    ),
    "references in a tag": (
        "\\begin{equation}a\\label{e}\\end{equation}\\begin{equation}b\\tag{\\ref{e}a}\\label{ea}\\end{equation}"
        "\\begin{equation}c\\tag{\\ref{ea}$'$}\\label{eb}\\end{equation}By \\eqref{ea}, \\cref{eb}, $x_{\\ref{eb}}$.",
        ["a (1)", "b (1a)", "c (1a′)", "By (1a), Equation (1a′), x1a′."],
    ),
    "references in what a reference prints": (
        "\\newtheorem{thm}{Theorem}\\begin{thm}[Of \\ref{c}]\\label{t}A.\\end{thm}\\renewcommand{\\thethm}{\\ref{t}$'$}\\begin{thm}\\label{u}B.\\end{thm}"
        "\\begin{table}\\caption{For \\ref{t}\\label{c}}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\section{On \\cref{u}}\\label{s}"
        "\\begin{enumerate}[label=(\\ref{t}.\\arabic*)]\\item C\\label{i}\\end{enumerate}\\cref{u}; \\nameref{t}; \\nameref{c}; \\nameref{s}; \\ref{i}",
        ["Theorem 1 (Of 1) A.", "Theorem 1′ B.", "Table 1: For 1", "x", "1On Theorem 1′", "*(1.1) C", "Theorem 1′; Of 1; For 1; On Theorem 1′; (1.1)"],
    ),
    "text for formulas in the text": (
        "\\newcommand{\\ours}{\\text{FooNet}}\\section{On \\ours}\\ours{} is \\textbf{\\ours}, $\\ours$, \\text{a $x_{\\text{b}}$ \\emph{c}}, 3\\text{rd}, "
        "\\fbox{\\text{d}}, \\ensuremath{y_{\\text{e}}}. \\begin{tabular}{lS}\\ours&{\\text{Top}}\\\\\\text{[f]}&1.5\\end{tabular}",
        ["1On FooNet", "FooNet is FooNet, FooNet, a xb c, 3rd, d, ye.", "FooNet | Top", "[f] | 1.5"],
    ),
    "equations counted by hand": (
        "\\newcommand\\numberthis{\\addtocounter{equation}{1}\\tag{\\theequation}}\\newcommand\\also{\\refstepcounter{equation}\\tag{\\theequation}}"
        "\\begin{equation}z\\end{equation}one\\begin{align*}a\\\\c\\numberthis\\label{n}\\\\e\\also\\end{align*}two\\begin{equation}q\\tag{\\theequation$'$}\\label{q}\\end{equation}by"
        "\\begin{subequations}\\begin{align*}r\\numberthis\\label{r}\\end{align*}and\\begin{align}s\\end{align}\\end{subequations}so\\begin{equation}t\\end{equation}"
        "\\eqref{n}, \\cref{q}, \\eqref{r}",
        ["z (1)", "one", "ac (2)e (3)", "two", "q (3′)", "by", "r (4a)", "and", "s (4b)", "so", "t (5)", "(2), Equation (3′), (4a)"],
    ),
    "forms of numbers in a group": (
        "\\newtheorem{thm}{Theorem}\\newtheorem{lem}[thm]{Lemma}\\newenvironment{bis}[1]{\\renewcommand{\\thethm}{\\ref{#1}$'$}\\addtocounter{thm}{-1}\\begin{thm}}{\\end{thm}}"
        "\\begin{thm}\\label{t}A.\\end{thm}{\\renewcommand{\\thethm}{\\ref{t}$'$}\\begin{thm}\\label{u}B.\\end{thm}}\\begin{lem}\\label{v}C.\\end{lem}"
        "\\begin{bis}{t}\\label{b}D.\\end{bis}\\begin{thm}\\label{w}E.\\end{thm}\\ref{u}, \\ref{v}, \\ref{b}, \\ref{w}",
        ["Theorem 1 A.", "Theorem 1′ B.", "Lemma 3 C.", "Theorem 1′ D.", "Theorem 4 E.", "1′, 3, 1′, 4"],
    ),
    "forms of equation, table and item numbers in a group": (
        "\\renewcommand{\\theequation}{S\\arabic{equation}}\\begin{equation}a\\end{equation}one"
        "\\begingroup\\renewcommand{\\theequation}{P}\\renewcommand{\\theequation}{Q}\\begin{equation}b\\end{equation}\\endgroup two\\begin{equation}c\\end{equation}by"
        "\\begin{equation}\\renewcommand{\\theequation}{R}d\\end{equation}so\\begin{equation}e\\end{equation}"
        "\\begin{table}\\renewcommand{\\thetable}{S1}\\caption{F}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\begin{table}\\caption{G}\\begin{tabular}{l}y\\end{tabular}\\end{table}"
        "{\\renewcommand{\\labelenumi}{Q\\arabic{enumi}:}\\begin{enumerate}\\item h\\end{enumerate}}\\begin{enumerate}\\item i\\end{enumerate}",
        ["a (S1)", "one", "b (Q)", "two", "c (S3)", "by", "d (R)", "so", "e (S5)", "Table S1: F", "x", "Table 2: G", "y", "*Q1: h", "*i"],
    ),
    "the form of section numbers before the appendix": (
        "\\section{A}\\renewcommand{\\thesection}{\\Roman{section}}\\section{B}\\appendix\\section{C}\\label{c}\\ref{c}", ["1A", "II B", "A C", "A"],
    ),
    "titles of tables in one box of a figure": (
        "\\begin{figure}\\begin{minipage}{.4\\linewidth}\\begin{tabular}{l}x\\end{tabular}\\captionof{table}{A}\\label{a}\\begin{tabular}{l}y\\end{tabular}\\captionof{table}{B}\\label{b}"
        "\\end{minipage}\\begin{minipage}{.5\\linewidth}" + IMG + "\\caption{C}\\label{c}\\end{minipage}\\end{figure}"
        "\\begin{figure}\\begin{minipage}{.5\\linewidth}\\captionsetup{type=table}\\caption{D}\\label{d}\\begin{tabular}{l}z\\end{tabular}\\end{minipage}" + IMG + "\\caption{E}\\label{e}\\end{figure}"
        "\\ref{a}, \\ref{b}, \\ref{c}, \\ref{d}, \\ref{e}",
        ["Table 1: A", "x", "Table 2: B", "y", "Figure 1: C", "Table 3: D", "z", "Figure 2: E", "1, 2, 1, 3, 2"],
    ),
    "a space of xspace in a formula": (
        "\\newcommand{\\loss}{\\ensuremath{\\mathcal{L}}\\xspace}\\begin{align}a&=b+\\loss\\\\c&=\\loss\\end{align}The \\loss is $\\loss x$ or $y_{\\text{\\loss a}}$."
        "\\begin{equation}d=\\loss\\end{equation}\\begin{gather}e\\ \\\\f\\ \\label{f}\\end{gather}",
        ["a&=b+L (1)c&=L (2)", "The L is Lx or yL a.", "d=L (3)", "e (4)f (5)"],
    ),
    "a number sign in a macro": ("\\newcommand{\\best}{\\textbf{\\#1}}\\newcommand{\\two}[1]{a\\\\#1}\\best{} \\two{b}", ["#1 a/b"]),
    "macros for formulas in a column of formulas": (
        "\\newcommand{\\vx}{\\ensuremath{\\mathbf{x}}}\\begin{tabular}{l>{$}c<{$}}\\vx & \\vx_i+\\vx_j\\\\\\multicolumn{1}{>{$}l<{$}}{\\vx_k} & \\frac{\\vx}{2}\\end{tabular}",
        ["x | xi+xj", "xk | x2"],
    ),
    "labels inside an item": (
        "\\newtheorem{claim}{Claim}\\begin{enumerate}\\item A\\item \\begin{claim}\\label{c}B\\end{claim}\\label{i}\\item[Own] C\\label{o}\\begin{enumerate}[label*=\\arabic*]\\item D\\label{d}\\end{enumerate}\\end{enumerate}"
        "\\begin{enumerate}[label=\\arabic*.]\\item E\\begin{enumerate}[label*=\\arabic*.]\\item F\\label{f}\\end{enumerate}\\end{enumerate}\\ref{c}, \\ref{i}, \\ref{o}, \\ref{f}",
        ["*A", "*Claim 1 B", "*Own C", "*2.1 D", "*E", "*1.1. F", "1, 2, 2, 1.1."],
    ),
    "titles of parts": (
        "\\begin{figure}\\begin{subfigure}{.4\\linewidth}" + IMG + "\\caption*{Over}\\end{subfigure}\\begin{subfigure}{.4\\linewidth}" + IMG + "\\caption{Res}\\label{r}\\end{subfigure}\\end{figure}"
        "\\begin{figure}" + IMG + "\\caption[Short]{Long}\\label{l}\\end{figure}\\ref{r}, \\ref{l}, \\nameref{l}",
        ["Over | (a) Res", "Figure 2: Long", "1a, 2, Short"],
    ),
    "merged cells upwards below a filled one": (
        "\\begin{tabular}{lr}&1\\\\\\dag&2\\\\\\multirow{-3}{*}{A}&3\\end{tabular}\\begin{tabular}{lr}\\dag&1\\\\&2\\\\\\multirow{-3}{*}{B}&3\\end{tabular}",
        [" | 1", "† | 2", "A | 3", "† | 1", "B | 2", " | 3"],
    ),
    "theorems that count with the equations": (
        "\\numberwithin{equation}{section}\\newtheorem{claim}[equation]{Claim}\\section{A}\\begin{equation}a\\end{equation}\\begin{claim}\\label{c}B\\begin{equation}d\\label{d}\\end{equation}\\end{claim}"
        "\\begin{claim}\\label{e}F\\end{claim}\\ref{c}, \\ref{d}, \\ref{e}",
        ["1A", "a (1.1)", "Claim 1.2 B", "d (1.3)", "Claim 1.4 F", "1.2, 1.3, 1.4"],
    ),
    "a row end before the end of a formula": (
        "\\begin{align}a\\\\ \\end{align}\\begin{gather}b\\\\ \\nonumber\\end{gather}\\begin{equation}c\\label{c}\\end{equation}\\ref{c}", ["a (1) (2)b (3)", "c (4)", "4"],
    ),
    "tags with a counter": (
        "\\begin{align}a\\tag{\\theequation a}\\\\b\\tag{\\theequation}\\addtocounter{equation}{1}\\label{b}\\end{align}"
        "\\begin{table}\\caption{C}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\begin{equation}d\\tag{T\\thetable}\\label{d}\\end{equation}\\ref{b}, \\ref{d}",
        ["a (0a)b (1)", "Table 1: C", "x", "d (T1)", "1, T1"],
    ),
    "labels with a space": ("\\section{A}\\label{sec:my first}\\ref{sec:my first}, \\nameref{sec:my\nfirst}", ["1A", "1, A"]),
    "lines in a cell with a tabularnewline": (
        "\\begin{tabular}{lp{3cm}l}A & \\raggedright b\\\\c & {\\centering d}\\\\E & \\centering f\\\\g\\tabularnewline H\\end{tabular}", ["A | b/c | d", "E | f/g | ", "H |  | "],
    ),
    # after \\centering and its kin a row end is a line end until the cell or the group ends
    "lines of a centred cell": (
        "\\begin{tabular}{lp{3cm}l}Base & \\centering Train\\\\set & 712\\\\Two & \\raggedright a\\\\[2pt]b\\\\*c & 1\\\\Ours & {\\centering d\\\\e} f & 2\\\\\\end{tabular}",
        ["Base | Train/set | 712", "Two | a/b/c | 1", "Ours | d/e f | 2"],
    ),
    "lines of a centred column": (
        "\\newcolumntype{C}{>{\\centering}p{3cm}}\\begin{longtable}{l*{2}{C}>{\\raggedleft\\arraybackslash}p{3cm}}\\multicolumn{4}{c}{Head}\\\\\\hline\\endhead a & b\\\\c & d\\\\e & f\\\\"
        "g & h & \\arraybackslash i\\\\j & \\multicolumn{3}{>{\\centering}p{4cm}}{k\\\\l}\\\\\\end{longtable}",
        ["Head", "a | b/c | d/e | f", "g | h | i | ", "j | k/l"],
    ),
    "a centred last cell": (
        "\\begin{tabular}{lp{3cm}}a & \\centering b\\\\c\\tabularnewline d & \\centering\\arraybackslash e\\\\f & \\centering g\\\\h\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{p{3cm}}\\centering a\\\\b\\\\\\end{tabular}",
        ["a | b/c", "d | e", "f | g/h", "a/b"],
    ),
    "a centred last cell as its author meant it": (  # LaTeX stops at these: an extra & or a rule in a cell
        "\\begin{tabular}{lp{3cm}}a & \\centering b\\\\c & \\centering d\\\\\\hline e & f\\\\\\end{tabular}\n\n\\begin{tabular}{lp{3cm}l}a & \\centering b\\\\c & d & e\\\\\\end{tabular}",
        ["a | b", "c | d", "e | f", "a | b | ", "c | d | e"],
    ),
    "a row end in braces": (
        "\\newcommand{\\mid}[1]{{\\centering #1}}\\begin{tabular}{p{3cm}l}\\mid{a\\\\b} & 1\\\\\\textbf{\\raggedright c\\\\d} & 2\\\\\\multirow{2}{2cm}{e\\\\f} & 3\\\\& 4\\\\g\\footnote{h\\\\i} & 5\\\\\\end{tabular}",
        ["a/b | 1", "c/d | 2", "e/f | 3", " | 4", "g | 5", "h/i"],
    ),
    "text beside a merged cell": (
        "\\begin{tabular}{lll}\\multirow{2}{*}{Ours}$^{\\dagger}$ & 92 & a\\\\& 93 & b\\\\\\multirow{2}{*}{Base}\\tnote{a} (old) & 1 & c\\\\x & 2 & d\\\\\\multirow{2}{*}{A}\\multirow{2}{*}{B}\\footnote{Note.} & 3 & e\\\\& 4 & f\\\\"
        "\\textbf{\\multirow{2}{*}{C}} & 5 & g\\\\& 6 & h\\\\\\multicolumn{2}{c}{D}$^{\\dagger}$ & i\\\\\\multicolumn{2}{c}{\\multirow{2}{*}{E}}$^{\\dagger}$ & j\\\\\\multicolumn{2}{c}{} & k\\\\\\end{tabular}",
        ["Ours\u200b† | 92 | a", " | 93 | b", "Basea (old) | 1 | c", "x | 2 | d", "AB | 3 | e", " | 4 | f", "C | 5 | g", " | 6 | h", "D\u200b† | i", "E\u200b† | j", " | k", "Note."],
    ),
    "merged cells upwards with the text of their column": (
        "\\begin{tabular}{l>{[}c<{]}l}A & x & 1\\\\B & & 2\\\\C & \\multirow{-2}{*}{Ours}$^{\\dagger}$ & 3\\\\D & y & 4\\\\E & \\multirow{-2}{*}{Base} & 5\\\\\\end{tabular}",
        ["A | [x] | 1", "B | [Ours\u200b†] | 2", "C |  | 3", "D | [y] | 4", "E | [Base] | 5"],
    ),
    "a kind of caption that ends with its group": (
        "\\begin{table}{\\captionsetup{type=figure}\\caption{A}\\label{a}}\\caption{B}\\label{b}\\begin{tabular}{l}x\\end{tabular}\\end{table}"
        "\\begin{figure}\\parbox{5cm}{\\captionsetup{type=table}\\caption{C}\\label{c}\\begin{tabular}{l}y\\end{tabular}}" + IMG + "\\caption{D}\\label{d}\\end{figure}\\ref{a}, \\ref{b}, \\ref{c}, \\ref{d}",
        ["Figure 1: A", "Table 1: B", "x", "Table 2: C", "y", "Figure 2: D", "1, 1, 2, 2"],
    ),
    "parts with a short title or without a letter": (
        "\\begin{figure}\\subcaptionbox[Short]{Long\\label{s}}{" + IMG + "}\\subcaptionbox*{Plain}{" + IMG + "}\\subcaptionbox[S]{More\\label{m}}[3cm][c]{" + IMG + "}\\caption{F}\\end{figure}\\ref{s}, \\ref{m}",
        ["(a) Long | Plain | (b) More", "Figure 1: F", "1a, 1b"],
    ),
    "titles of the other kind deep in a float": (
        "\\begin{figure}\\begin{minipage}{5cm}\\begin{center}\\captionof{table}{A}\\label{a}\\begin{tabular}{l}x\\end{tabular}\\end{center}\\end{minipage}" + IMG + "\\caption{B}\\label{b}\\end{figure}"
        "\\begin{table}\\caption{C}\\label{c}\\begin{tabular}{l}y\\end{tabular}\\begin{minipage}{5cm}\\begin{center}" + IMG + "\\captionof{figure}{D}\\label{d}\\end{center}\\end{minipage}\\end{table}"
        "\\begin{figure}\\begin{center}\\begin{minipage}{5cm}" + IMG + "\\caption{E}\\label{e}\\end{minipage}\\begin{minipage}{5cm}\\captionof{table}{F}\\label{f}\\begin{tabular}{l}z\\end{tabular}\\end{minipage}\\end{center}\\end{figure}"
        "\\ref{a}, \\ref{b}, \\ref{c}, \\ref{d}, \\ref{e}, \\ref{f}",
        ["Table 1: A", "x", "Figure 1: B", "Table 2: C", "y", "Figure 2: D", "Figure 3: E", "Table 3: F", "z", "1, 1, 2, 2, 3, 3"],
    ),
    "row ends that belong to something in the cell": (
        "\\begin{tabular}{>{\\centering}p{3cm}>{$}c<{$}l}\\begin{small}a\\\\b\\end{small} & \\sum_{\\substack{i\\\\j}}x & 1\\\\c\\\\\\nopagebreak d & y & 2\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{>{{\\centering}}p{3cm}l}a\\\\b & 1\\\\\\RaggedRight [c]\\\\d & 2\\\\\\end{tabular}",
        ["a/b | ij\u200bx | 1", "c/d | y | 2", "a | ", "b | 1", "[c] | ", "d | 2"],
    ),
    "text beside merged cells with a format": (
        "\\begin{tabular}{>{$}c<{$}>{\\textpm}ll}\\multirow{2}{*}{$x$}^{\\dagger} &  & 1\\\\ & \\multirow{-2}{*}{Ours} & 2\\\\"
        "\\multicolumn{2}{>{[}c<{]}}{Head}$^{\\dagger}$ & 3\\\\\\multicolumn{2}{>{$}c<{$}}{\\alpha}$^{\\dagger}$ & 4\\\\\\end{tabular}",
        ["x† | ±Ours | 1", " |  | 2", "[Head]\u200b† | 3", "α\u200b† | 4"],
    ),
    "alignments that leave the row end as it is": (  # those of ragged2e; its \\justifying takes it as \\centering does
        "\\begin{tabular}{>{\\RaggedRight}p{3cm}ll}Vision\\\\ResNet & 76.1 & 25\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{lp{3cm}r}a & \\Centering b\\\\c & 92\\\\d & \\RaggedLeft e\\\\f & 93\\\\g & \\justifying h\\\\i & 94\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{l>{\\justifying}p{3cm}r}a & b\\\\c & 95\\\\\\end{tabular}",
        ["Vision |  | ", "ResNet | 76.1 | 25", "a | b | ", "c | 92 | ", "d | e | ", "f | 93 | ", "g | h/i | 94", "a | b/c | 95"],
    ),
    "an alignment in a group of the column": (
        "\\begin{tabular}{>{{\\centering\\textit{x}}}p{3cm}l}Text\\\\News & 712\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{p{3cm}l}\\centering {\\bfseries Header\\\\} Sub & 1\\\\{\\centering a\\\\} b & 2\\\\\\end{tabular}",
        ["xText | ", "xNews | 712", "Header/ Sub | 1", "a/ b | 2"],
    ),
    "a merged cell in one whose column prints": (
        "\\begin{tabular}{lcr}a & \\multicolumn{1}{>{(}c<{)}}{\\multirow{2}{*}{b} x} & c\\\\d & & e\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{lcr}a & \\multicolumn{1}{c@{ kg}}{\\multirow{2}{*}{b}$^{*}$} & c\\\\d & & e\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{lll}\\multicolumn{2}{>{[}c<{]}}{\\multirow{2}{*}{M}} Post & a\\\\ & & b\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{lcr}a & \\multicolumn{1}{>{$}c<{$}}{\\multirow{2}{*}{x}^{2}} & c\\\\d & & e\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{>{$}c<{$}l}{\\multirow{2}{*}{$x$}} & a\\\\ & b\\\\\\end{tabular}",
        ["a | (b x) | c", "d |  | e", "a | b\u200b* kg | c", "d |  | e", "[M] Post | a", " | b", "a | x2 | c", "d |  | e", "x | a", " | b"],
    ),
    "an empty wide cell below a merged one": (
        "\\begin{tabular}{lll}\\multirow{2}{*}{Ours} & b & c\\\\ \\multicolumn{2}{l}{} & 712\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{llll}a & \\multirow{2}{*}{Ours} & b & c\\\\ x & \\multicolumn{2}{l}{} & 712\\\\\\end{tabular}",
        ["Ours | b | c", " |  | 712", "a | Ours | b | c", "x |  |  | 712"],
    ),
    "columns and cells without braces": (
        "\\begin{tabular}{l>\\centering p{3cm}r}a & b\\\\c & 92\\\\\\end{tabular}\n\n\\begin{tabular}{l*{2}c}a & b & c\\\\\\multicolumn2l{d} & e\\\\\\end{tabular}\n\n"
        "\\begin{tabular}{l>$c<$}a & x^2\\\\\\multicolumn{1}l{b} & y\\\\\\end{tabular}",
        ["a | b/c | 92", "a | b | c", "d | e", "a | x2", "b | y"],
    ),
    "a text with a formula in a column of formulas": (
        "\\begin{tabular}{>{$}c<{$}l}\\multirow{2}{*}{$\\alpha$}\\text{ ($n=5$)} & 1\\\\ & 2\\\\\\beta+\\text{\\$5} & 3\\\\\\multicolumn{1}{>{$}c<{$}}{\\gamma\\text{ for $n$}} & 4\\\\\\end{tabular}",
        ["\u03b1 (n=5) | 1", " | 2", "\u03b2+$5 | 3", "\u03b3 for n | 4"],
    ),
    "a macro that ends the row before a rule": (
        "\\newcommand{\\row}[2]{#1 & #2\\tabularnewline}\\newcommand{\\tl}{\\tabularnewline}\\begin{tabular}{ll}\n\\row{a}{0.81}\n\\midrule\n\\row{0.25}{0.92}\n\\row{b}{0.9}\n"
        "\\multicolumn{2}{l}{Two}\\tl\n\n\\multicolumn{2}{l}{Three}\\tl\n\\bottomrule\n\\end{tabular}",
        ["a | 0.81", "0.25 | 0.92", "b | 0.9", "Two", "Three"],
    ),
    "a macro that opens a condition, used twice": (
        "\\newif\\ifanon\\anontrue\\newcommand{\\blind}{\\ifanon}\\iffalse\\iftoggle{x}{a}{b}\\fi Text. \\blind Anonymous\\else Alice\\fi. \\blind A lab\\else MIT\\fi.",
        ["Text. Anonymous. A lab."],
    ),
    "a merged cell whose text is one token": ("\\begin{tabular}{ll}\\multirow{2}*x&a\\\\&b\\\\\\multirow2*{y}&c\\\\&d\\\\\\end{tabular}", ["x | a", " | b", "y | c", " | d"]),
    "a count that is a macro": (
        "\\newcommand{\\two}{2}\\begin{tabular}{ll}\\multicolumn\\two{c}{Wide}\\\\\\multicolumn{1}{c}{\\multirow\\two*{x}}&a\\\\&b\\\\\\multicolumn{\\two}{c}{Last}\\\\\\end{tabular}",
        ["Wide", "x | a", " | b", "Last"],
    ),
    "a condition of the template behind a row end": (
        "\\newif\\ifanon\\anontrue\\begin{tabular}{l}\\ifanon Anonymous\\else Alice\\\\\\ifblind X\\fi Bob\\fi\\\\\\end{tabular}",
        ["Anonymous"],
    ),
    "a part without a title before one with a title": (
        "\\begin{figure}\\subfloat{" + IMG + "}\\begin{subfigure}{3cm}" + IMG + "\\caption{B\\label{b}}\\end{subfigure}\\caption{F}\\end{figure}"
        "\\begin{figure}\\subfloat{" + IMG + "}\\begin{minipage}{3cm}" + IMG + "\\subcaption{C}\\label{c}\\end{minipage}\\subfloat{" + IMG + "}\\caption{G}\\end{figure}\\ref{b}, \\ref{c}",
        [" | (b) B", "Figure 1: F", " | (b) C | ", "Figure 2: G", "1b, 2b"],
    ),
    "a part with an empty title has a letter, one without a title has none": (
        "\\begin{figure}\\subfloat{" + IMG + "}\\subfloat[]{" + IMG + "}\\subfloat[C\\label{c}]{" + IMG + "}\\caption{F}\\end{figure}\\ref{c}",
        [" | (b) | (c) C", "Figure 1: F", "1c"],
    ),
    "two titles with parts of a figure": (
        "\\begin{figure}\\subfloat[A\\label{a}]{" + IMG + "}\\subfloat[B]{" + IMG + "}\\caption{One}\\label{o}\\subfloat[C\\label{c}]{" + IMG + "}\\caption{Two}\\label{t}\\end{figure}"
        "\\begin{figure}\\caption{Main}\\label{m}\\begin{subfigure}{3cm}" + IMG + "\\caption{D}\\label{d}\\end{subfigure}\\begin{subfigure}{3cm}" + IMG + "\\caption{E}\\end{subfigure}\\end{figure}"
        "\\ref{a}, \\ref{o}, \\ref{c}, \\ref{t}, \\ref{m}, \\ref{d}",
        ["(a) A | (b) B", "Figure 1: One", "(a) C", "Figure 2: Two", "(a) D | (b) E", "Figure 3: Main", "1a, 1, 2a, 2, 3, 3a"],
    ),
    "two titles with parts of a table": (
        "\\begin{table}\\begin{center}\\caption{One}\\label{o}\\begin{subtable}{3cm}\\caption{A}\\begin{tabular}{l}x\\end{tabular}\\end{subtable}\\caption{Two}\\begin{subtable}{3cm}\\caption{B}\\label{b}\\begin{tabular}{l}y\\end{tabular}\\end{subtable}"
        "\\end{center}\\end{table}\\begin{table}\\subfloat[C\\label{c}]{\\begin{tabular}{l}z\\end{tabular}}\\caption{Three}\\subfloat[D\\label{d}]{\\begin{tabular}{l}w\\end{tabular}}\\caption{Four}\\end{table}\\ref{o}, \\ref{b}, \\ref{c}, \\ref{d}",
        ["Table 1: One", "(a) A", "x", "Table 2: Two", "(a) B", "y", "z", "(a) C", "Table 3: Three", "w", "(a) D", "Table 4: Four", "1, 2a, 3a, 4a"],
    ),
    "a title stays with its picture when another one follows": (  # pandoc puts it below all pictures of a figure
        "\\begin{figure}\\begin{center}\\begin{minipage}{4cm}" + IMG + "\\caption{A}\\label{a}\\end{minipage}\\begin{minipage}{4cm}Text. " + IMG + "\\end{minipage}\\end{center}\\end{figure}\\ref{a}\n\n"
        "\\begin{figure}\\begin{minipage}{4cm}\\caption{B}\\end{minipage}\\begin{minipage}{4cm}Both. " + IMG + IMG + "\\end{minipage}\\end{figure}",
        ["Figure 1: A", "Text.", "1", "Both.", "Figure 2: B"],
    ),
    "a line in a cell is no row for a column that counts or sets formulas": (
        "\\newcounter{r}\\newcolumntype{N}{>{\\stepcounter{r}\\ther}l}\\begin{tabular}{N>{\\centering}p{3cm}}&one\\\\two\\tabularnewline &three\\tabularnewline\\end{tabular}\n\n"
        "\\begin{tabular}{>{$}l<{$}p{3cm}}x&\\centering one\\\\\\ensuremath{y_1} {a\\\\b}\\tabularnewline y_2&three\\tabularnewline\\end{tabular}",
        ["1 | one/two", "2 | three", "x | one/y1 a/b", "y2 | three"],
    ),
    "a title for the picture behind a table": (
        "\\begin{table}\\begin{tabular}{l}one\\end{tabular} Words. " + IMG + "\\captionof{figure}{A}\\end{table}", ["one", "Words.", "Figure 1: A"],
    ),
    "two titles in one box beside another table": (  # the first one went to the table of the other box
        "\\begin{table}\\begin{minipage}{3cm}\\begin{tabular}{l}one\\end{tabular}\\end{minipage} "
        "\\begin{minipage}{7cm}\\caption{A}\\begin{tabular}{l}two\\end{tabular} more \\caption*{B}\\end{minipage}\\end{table}",
        ["one", "Table 1: A", "B", "two", "more"],
    ),
    "titles in boxes of one float": (
        "\\begin{table}\\begin{center}\\begin{tabular}{l}x\\end{tabular}\\caption{First}\\label{a}\\end{center}\\begin{center}\\begin{tabular}{l}y\\end{tabular}\\caption{Second}\\label{b}\\end{center}\\end{table}\n\n"
        "\\begin{table}\\begin{center}\\caption{Third}\\begin{tabular}{l}x\\end{tabular}\\caption{Fourth}\\begin{tabular}{l}y\\end{tabular}\\end{center}\\end{table}\n\n"
        "\\begin{figure}\\begin{minipage}{4cm}\\begin{center}" + IMG + "\\caption{Left}\\end{center}\\end{minipage}\\hfill\\begin{minipage}{4cm}\\begin{center}" + IMG + "\\caption{Right}\\end{center}\\end{minipage}\\end{figure}\n\n"
        "\\ref{a}, \\ref{b}",
        ["Table 1: First", "x", "Table 2: Second", "y", "Table 3: Third", "x", "Table 4: Fourth", "y", "Figure 1: Left", "Figure 2: Right", "1, 2"],
    ),
    "tables beside those with the titles": (  # each title stands over one table only
        "\\begin{figure}\\begin{minipage}{6cm}\\begin{tabular}{l}x\\end{tabular}\\captionof{table}{A}\\begin{tabular}{l}y\\end{tabular}\\begin{tabular}{l}z\\end{tabular}\\captionof{table}{B}\\end{minipage}\\end{figure}\n\n"
        "\\begin{table}\\begin{center}\\begin{tabular}{l}v\\end{tabular} \\begin{tabular}{l}w\\end{tabular}\\caption{C}\\end{center}\\end{table}",
        ["Table 1: A", "x", "y", "Table 2: B", "z", "v", "Table 3: C", "w"],
    ),
    "a title between tables, or in the box of one": (  # it stands over the next one, or over the one in its box
        "\\begin{table}\\begin{tabular}{l}a\\end{tabular}\\caption{One}\\begin{tabular}{l}b\\end{tabular}\\begin{tabular}{l}c\\end{tabular}\\end{table}\n\n"
        "\\begin{table}\\begin{minipage}{4cm}\\begin{tabular}{l}d\\end{tabular}\\caption{Two}\\end{minipage}\\begin{minipage}{4cm}\\begin{tabular}{l}e\\end{tabular}\\end{minipage}\\end{table}\n\n"
        "\\begin{table}{\\begin{tabular}{l}f\\end{tabular}}{\\caption{Three}\\begin{tabular}{l}g\\end{tabular}}{\\begin{tabular}{l}h\\end{tabular}}\\end{table}\n\n"
        "\\begin{table}\\begin{threeparttable}\\begin{tabular}{l}i\\end{tabular}\\caption{Four}\\begin{tablenotes}\\item Note.\\end{tablenotes}\\end{threeparttable}\\begin{tabular}{l}j\\end{tabular}\\end{table}",
        ["a", "Table 1: One", "b", "c", "Table 2: Two", "d", "e", "f", "Table 3: Three", "g", "h", "Table 4: Four", "i", "Note.", "j"],
    ),
    "a title in a minipage": (
        "\\begin{table}\\begin{tabular}{l}x\\end{tabular}\\caption{The\\hfill\\begin{minipage}{2cm}Site\\end{minipage}\\ \\par of\\\\par}\\end{table}\\begin{figure}\\begin{minipage}{4cm}" + IMG
        + "\\caption{\\begin{minipage}{2cm}Left\\end{minipage}}\\end{minipage}\\end{figure}\\begin{figure}\\subcaptionbox{\\begin{minipage}{2cm}Part\\end{minipage}}{" + IMG + "}\\end{figure}",
        ["Table 1: The Site/of/par", "x", "Figure 1: Left", "(a) Part"],
    ),
    "a box with a title in a box with a title": (
        "\\begin{figure}\\begin{minipage}{6cm}" + IMG + "\\begin{center}\\begin{tabular}{l}y\\end{tabular}\\captionof{table}{Inner}\\label{t2}\\end{center}\\captionof{table}{Outer}\\label{t1}\\end{minipage}"
        "\\caption{F}\\label{f}\\end{figure}\\ref{t1}, \\ref{t2}, \\ref{f}",
        ["Table 1: Inner", "y", "Table 2: Outer", "Figure 1: F", "2, 1, 1"],
    ),
    "captions of the other kind in groups": (
        "\\begin{figure}{\\begin{tabular}{l}x\\end{tabular}\\captionsetup{type*=table}\\caption{A}\\label{a}}" + IMG + "\\caption{B}\\label{b}\\end{figure}"
        "\\begin{figure}\\begin{minipage}{4cm}\\captionof{table}{C}\\label{c}\\begin{tabular}{l}y\\end{tabular}\\end{minipage}\\begin{minipage}{4cm}\\captionof{table}{D}\\label{d}"
        "\\begin{tabular}{l}z\\end{tabular}\\end{minipage}\\captionof{table}{E}\\label{e}" + IMG + "\\caption{F}\\label{f}\\end{figure}\\ref{a}, \\ref{b}, \\ref{c}, \\ref{d}, \\ref{e}, \\ref{f}",
        ["Table 1: A", "x", "Figure 1: B", "Table 2: C", "y", "Table 3: D", "z", "Table 4: E", "Table 5: F", "1, 1, 2, 3, 4, 5"],
    ),
    "a title without a box between two boxes": (
        "\\begin{figure}\\parbox{4cm}{\\captionof{table}{A}\\label{a}\\begin{tabular}{l}x\\end{tabular}}\\captionof{table}{B}\\label{b}\\parbox{4cm}{\\captionof{table}{C}\\label{c}}\\captionof{table}{D}\\label{d}"
        + IMG + "\\end{figure}\\ref{a}, \\ref{b}, \\ref{c}, \\ref{d}",
        ["Table 1: A", "x", "Table 2: B", "Table 3: C", "Table 4: D", "1, 2, 3, 4"],
    ),
    "a part before the title that sets the kind": (  # it is one of the figure around, as in LaTeX; behind the title or \\captionsetup it is one of the table
        "\\begin{figure}{\\subcaptionbox{S\\label{s}}{" + IMG + "}\\captionof{table}{B}\\label{b}\\begin{tabular}{l}w\\end{tabular}}\\end{figure}\\autoref{s}, \\ref{b}.\n\n"
        "\\begin{figure}{\\captionof{table}{C}\\subcaptionbox{T\\label{t}}{\\begin{tabular}{l}x\\end{tabular}}}" + IMG + "\\caption{D}\\end{figure}\\autoref{t}.\n\n"
        "\\begin{figure}{\\captionsetup{type=table}\\subcaptionbox{U\\label{u}}{\\begin{tabular}{l}y\\end{tabular}}\\caption{E}}" + IMG + "\\caption{F}\\end{figure}\\autoref{u}.",
        ["(a) S", "Table 1: B", "w", "Figure 1a, 1.", "Table 2: C", "x", "(a) T", "Figure 2: D", "Table 2a.", "y", "(a) U", "Table 3: E", "Figure 3: F", "Table 3a."],
    ),
    "the box a caption stands for": (  # with its picture and its key; the legend and the picture beside it stay
        "\\begin{table}\\begin{minipage}{4cm}\\begin{tabular}{l}x\\end{tabular}\\caption{A}\\end{minipage}\\begin{minipage}{4cm}" + IMG + "\\begin{tabular}{l}key\\end{tabular}"
        "\\begin{center}\\captionof{figure}{B}\\end{center}\\end{minipage}\\end{table}\n\nThen.\n\n"
        "\\begin{figure}" + IMG + "\\begin{center}\\begin{minipage}{4cm}\\begin{tabular}{l}y\\end{tabular}\\captionof{table}{C}\\end{minipage}\\begin{minipage}{4cm}Legend.\\end{minipage}\\end{center}"
        "\\caption{D}\\end{figure}",
        ["Table 1: A", "x", "key", "Figure 1: B", "Then.", "Legend.", "Figure 2: D", "Table 2: C", "y"],
    ),
    "parts of a figure without a float": (
        "\\begin{minipage}{9cm}\\captionsetup{type=figure}\\subcaptionbox{L\\label{l}}{" + IMG + "}\\subcaptionbox{R\\label{r}}{" + IMG + "}\\caption{A}\\label{a}\\end{minipage}"
        "\\begin{table}\\caption{B}\\begin{tabular}{l}x\\end{tabular}\\begin{minipage}{9cm}\\captionsetup{type=figure}\\subfloat[S\\label{s}]{" + IMG + "}\\caption{C}\\end{minipage}\\end{table}"
        "\\begin{figure}\\subfloat{" + IMG + "}\\subfloat{" + IMG + "}\\caption{D}\\end{figure}\\ref{l}, \\ref{r}, \\ref{a}, \\ref{s}",
        ["(a) L | (b) R", "Figure 1: A", "Table 1: B", "x", "(a) S", "Figure 2: C", " | ", "Figure 3: D", "1a, 1b, 1, 2a"],
    ),
    "accents on a letter without its dot": ("Mart\\'{\\i}nez, na\\\"{\\i}ve, \\^\\i le, \\v{\\j}, a\\\\'{\\i}.", ["Martínez, naïve, île, ǰ, a/’ı."]),
    "a number form in a group that ends with its subequations": (
        "{\\renewcommand{\\theequation}{P\\arabic{equation}}\\begin{subequations}\\begin{align}a\\label{a}\\\\b\\end{align}\\end{subequations}}"
        "\\begin{equation}c\\label{c}\\end{equation}\\ref{a}, \\ref{c}",
        ["a (P1a)b (P1b)", "c (2)", "P1a, 2"],
    ),
    "a counter set directly behind subequations": (
        "\\begin{subequations}\\begin{align}a\\end{align}\\end{subequations}\\setcounter{equation}{5}\\begin{equation}c\\label{c}\\end{equation}\\ref{c}",
        ["a (1a)", "c (6)", "6"],
    ),
    "a late label of a table in a list": (
        "\\begin{enumerate}\\item First.\\item Second:\\begin{table}[h]\\caption{Summary}\\begin{tabular}{l}x\\end{tabular}\\label{t}\\end{table}\\end{enumerate}See \\ref{t}.",
        ["*First.", "*Second:", "Table 1: Summary", "x", "See 1."],
    ),
    "the title of a long table with a formula column": (
        "\\newcommand{\\ours}{Orange\\xspace}\\begin{longtable}{>{$}c<{$}l}\\caption{Results of \\ours for all}\\label{lt}\\\\d_0 & val \\\\\\end{longtable}\\ref{lt}",
        ["Table 1: Results of Orange for all", "d0 | val", "1"],
    ),
    "a theorem in a theorem": (
        "\\newtheorem{thm}{Theorem}\\newtheorem{clm}[thm]{Claim}\\begin{thm}\\label{o}A.\\begin{clm}\\label{i}B.\\end{clm}\\end{thm}\\ref{o}, \\ref{i}",
        ["Theorem 1 A.", "Claim 2 B.", "1, 2"],
    ),
    "a figure of parts with its own number form": (
        "\\begin{figure}\\renewcommand{\\thefigure}{S1}\\begin{subfigure}{.4\\linewidth}\\includegraphics{figures/result.png}\\caption{A}\\label{fa}\\end{subfigure}\\end{figure}\\ref{fa}",
        ["(a) A", "S1a"],
    ),
    "rows counted by a column of a long table": (
        "\\newcounter{row}\\begin{longtable}{>{\\refstepcounter{row}\\therow. }ll}\\caption{Cap}\\label{t}\\\\ \\hline\\endfirsthead\\caption[]{(continued)}\\\\ \\hline\\endhead one\\label{a} & a\\\\ two\\label{b} & b\\\\\\end{longtable}\\setcounter{row}{0}\\begin{longtable}{>{\\refstepcounter{row}\\therow. }ll}\\caption*{No}\\\\ \\toprule one & a\\\\\\end{longtable}\\ref{t}, \\ref{a}, \\ref{b}",
        ["Table 1: Cap", "1. one | a", "2. two | b", "No", "1. one | a", "1, 1, 2"],
    ),
    "rows counted by a column in the last foot": (
        "\\newcounter{row}\\begin{longtable}{>{\\stepcounter{row}\\therow}ll}A & b\\\\\\endlastfoot X & c\\\\ Y & d\\\\\\end{longtable}",
        ["2X | c", "3Y | d", "1A | b"],
    ),
    "rows counted below rules with a thickness": (
        "\\newcounter{row}\\begin{tabular}{>{\\refstepcounter{row}\\therow}cl}\\toprule[1.5pt]\\multicolumn{1}{c}{No.} & A\\\\ \\midrule [0.75pt] & a\\\\ \\label{b}& b\\\\ \\bottomrule[1.5pt]\\end{tabular}\\ref{b}",
        ["No. | A", "1 | a", "2 | b", "2"],
    ),
    "rows counted below coloured titles of groups": (
        "\\newcounter{row}\\begin{tabular}{>{\\refstepcounter{row}R\\therow}cl}\\toprule\\rowcolor{gray!25}\\multicolumn{1}{c}{Run} & A\\\\ \\midrule\\rowcolor[gray]{0.9}[2pt][2pt]\\multicolumn{2}{l}{In air}\\\\ & a\\\\ \\addlinespace\\rowcolor{gray!10}\\multicolumn{2}{l}{In water}\\\\ \\rowcolor{red}\\label{b} & b\\\\ \\end{tabular}\\ref{b}",
        ["Run | A", "In air", "R1 | a", "In water", "R2 | b", "2"],
    ),
    "titles of groups in a column of formulas": (
        "\\begin{tabular}{>{$}l<{$}l}\\toprule[1pt]\\rowcolor{gray}\\multicolumn{2}{l}{In air}\\\\ \\midrule[1pt]\\addlinespace\\multicolumn{2}{l}{In water}\\\\ x^2 & b\\\\ \\end{tabular}",
        ["In air", "In water", "x2 | b"],
    ),
    "a counting column joined to the next": (
        "\\newcounter{row}\\begin{tabular}{>{\\refstepcounter{row}\\therow}l@{.}ll} &2 & a\\\\ &4 & b\\\\\\end{tabular}",
        ["1.2 | a", "2.4 | b"],
    ),
    "a form set in a cell of lines": (
        "\\newcounter{row}\\begin{tabular}{>{\\raggedright}p{4cm}l}\\renewcommand{\\therow}{\\Alph{row}}\\refstepcounter{row}\\therow\\ one \\\\ \\therow\\ again & x\\tabularnewline \\therow\\ next & y\\end{tabular}",
        ["A one/A again | x", "1 next | y"],
    ),
    "rows counted in the parts of a table": (
        "\\newcounter{row}[table]\\newcommand{\\n}{\\refstepcounter{row}\\therow}\\begin{table}\\subcaptionbox{A}{\\begin{tabular}{ll}\\n&x\\\\\\n&y\\end{tabular}}\\subcaptionbox{B}{\\begin{tabular}{ll}\\n&z\\\\\\n&w\\end{tabular}}\\caption{All}\\end{table}",
        ["1 | x", "2 | y", "(a) A", "1 | z", "2 | w", "(b) B", "Table 1: All"],
    ),
    "a condition in a column format": (
        "\\newif\\ifwide\\widetrue\\begin{tabular}{l\\ifwide l\\fi l}a & 1 & 5\\\\c & 3 & 6\\end{tabular}",
        ["a | 1 | 5", "c | 3 | 6"],
    ),
    "a merged formula beside another": (
        "\\begin{tabular}{ll}\\multicolumn{1}{>{$}c<{$}}{\\multirow{2}{*}{$\\alpha+\\beta$} $z$} & a\\\\ & b\\end{tabular}\\begin{tabular}{>{$}l<{$}l}\\multirow{2}{*}{$x+\\beta$} and $z$ & a\\\\ & b\\end{tabular}",
        ["α+β z | a", " | b", "x+β and z | a", " | b"],
    ),
    "parts in boxes in a box": (
        "\\begin{table}\\begin{minipage}{9cm}\\begin{minipage}{4cm}\\subcaption{A}\\begin{tabular}{l}x\\end{tabular}\\end{minipage}\\begin{minipage}{4cm}\\subcaption{B}\\begin{tabular}{l}y\\end{tabular}\\end{minipage}\\caption{All}\\end{minipage}\\end{table}",
        ["(a) A", "x", "(b) B", "y", "Table 1: All"],
    ),
    "conditions in the form of a number": (
        "\\newtoggle{anon}\\toggletrue{anon}\\renewcommand{\\thetable}{\\iftoggle{anon}{A}{B}\\arabic{table}}\\renewcommand{\\labelenumi}{\\iftoggle{anon}{C}{D}}\\begin{table}\\caption{T}\\label{t}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\begin{enumerate}\\item One\\end{enumerate}\\ref{t}",
        ["Table A1: T", "x", "*C One", "A1"],
    ),
    "the end of a proof": ("\\begin{proof}[Proof of it]Easy.\\qedhere\\end{proof}", ["Proof of it. Easy.□"]),
}


def lines(data: bytes) -> list[str]:
    def words(node: ElementTree.Element) -> str:
        shown = "".join("/" if n.tag == f"{{{W}}}br" else n.text or "" for n in node.iter() if n.tag.endswith("}t") or n.tag == f"{{{W}}}br")
        return re.sub(r"[\s\u2004-\u200a]+", " ", shown).strip()

    out: list[str] = []

    def walk(node: ElementTree.Element) -> None:
        for child in node:
            if child.tag == f"{{{W}}}tr":
                out.append(" | ".join(words(cell) for cell in child.iter(f"{{{W}}}tc")))
            elif child.tag == f"{{{W}}}p":
                out.append(("*" if child.find(f".//{{{W}}}numPr") is not None else "") + words(child))
            else:
                walk(child)

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        walk(ElementTree.fromstring(archive.read("word/document.xml")))
        out = out[out.index("ZZZ") + 1 : len(out) - 1 - out[::-1].index("ZZZ")]
        walk(ElementTree.fromstring(archive.read("word/footnotes.xml")))
    return [line for line in out if line]


@pytest.mark.parametrize("name", SHOWN)
def test_word_shows_what_latex_prints(tmp_path: Path, name: str) -> None:
    body, expected = SHOWN[name]
    warnings, _, _, data = exported(tmp_path, "ZZZ\n\n" + body + "\n\nZZZ\n")
    assert lines(data) == expected
    assert not [lost for lost in warned(warnings, *ALL_LOST) if lost[2] != "\\rowcolor"]  # a colour is always told


@pytest.mark.parametrize(
    ("body", "token"),
    [
        ("\\rowcolors{2}{white}{gray}\\begin{tabular}{l}a\\\\b\\end{tabular}", "\\rowcolors"),
        ("\\ifdefined\\IEEEPARstart Alice.\\else Anonymous.\\fi", "\\ifdefined\\IEEEPARstart"),
        ("Aa\\footnotemark{} bb\\footnotemark{} cc.\\footnotetext{Note words.}", "\\footnotemark"),
        ("\\begin{figure}\\subcaptionbox{A}{" + IMG + "\\captionof{table}{B}}\\caption{C}\\end{figure}", "\\captionof{table}{B}"),
    ],
)
def test_what_goes_missing_is_named(tmp_path: Path, body: str, token: str) -> None:
    warnings, _, _, _ = exported(tmp_path, body + "\n")
    found = warned(warnings, *ALL_LOST)
    assert found and all(entry[2] == token for entry in found)


@pytest.mark.parametrize(
    ("body", "expected", "entries"),
    [
        (
            "\\begin{lemma}[Name]\\label{l}Aa.\\end{lemma}\\begin{lemma}Bb.\\end{lemma}By Lemma~\\ref{l}.",
            ["Lemma 1 (Name) Aa.", "Lemma 2 Bb.", "By Lemma 1."],
            [("theorem_of_template", None, "lemma")],
        ),
        (
            "\\begin{figure}\\caption{Best in \\textcolor{red}{red}.}" + IMG + "\\end{figure}\\textcolor{red}{91.0}",
            ["Figure 1: Best in red.", "91.0"],
            [("colour_lost", None, "\\textcolor")],
        ),
        (
            "\\begin{tabular}{ll}\\multirow{2}{*}{A}&1\\\\ \\noalign{\\hbox to 3cm{x}}&2\\\\ \\noalign{\\hbox to 3cm{x}}B&3\\end{tabular}",
            ["A | 1", " | 2", "B | 3"],
            [("command_skipped", None, "\\noalign{\\hbox to 3cm{x}}")],
        ),
        (  # a table that leaves the float of the other kind out of the argument of a command
            "\\begin{figure}" + IMG + "\\caption{A}\\textcolor{blue}{\\begin{tabular}{l}x\\end{tabular}\\captionof{table}{B}}\\foo{blue}{\\begin{tabular}{l}y\\end{tabular}\\captionof{table}{C}}\\end{figure}",
            ["Figure 1: A", "Table 1: B", "x", "Table 2: C", "y"],
            [("colour_lost", None, "\\textcolor"), ("command_skipped", None, "\\foo{blue}{}")],
        ),
        (
            "\\begin{table}\\captionsetup{labelformat=empty}\\caption{A}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\begin{align}b&=c\\tag{\\textbf{A1}}\\label{t}\\end{align}\\eqref{t}",
            ["Table 1: A", "x", "b&=c (A1)", "(A1)"],
            [("command_skipped", None, "\\captionsetup{labelformat=empty}"), ("command_skipped", None, "\\textbf")],
        ),
        (  # what only the template can tell is assumed, and said
            "\\ifdefined\\Checkmark Alice\\else Anonymous\\fi. \\ifx\\blind\\undefined Bob\\else Anonymous\\fi. \\ifanonymous Anonymous\\else Carol\\fi.",
            ["Alice. Bob. AnonymousCarol."],
            [("condition_undecided", None, x) for x in ("\\ifdefined\\Checkmark", "\\ifx\\blind", "\\ifanonymous")],
        ),
        (  # the words stand in their row, the merged cell in the rows above
            "\\begin{tabular}{lc}&First\\\\Next group \\multirow{-2}{*}{East}&Next\\\\&A\\\\\\dag\\multirow{-2}{*}{West}&B\\\\&C\\\\\\bfseries\\multirow{-2}{*}{Both}&D\\end{tabular}",
            [" | First", "Next group East | Next", " | A", "†West | B", "Both | C", " | D"],
            [("command_skipped", None, "\\multirow")] * 2,
        ),
        (  # nobody computes the count
            "\\begin{tabular}{ll}\\multicolumn{\\numexpr1+1\\relax}{c}{Wide}\\\\a&b\\end{tabular}", ["Wide | ", "a | b"],
            [("command_skipped", None, "\\multicolumn{\\numexpr1+1}")],
        ),
        (  # an environment that the template chooses is there twice, and one of them holds the text
            "\\ifpreprint\\begin{center}\\else\\begin{flushleft}\\fi Text.\\ifpreprint\\end{center}\\else\\end{flushleft}\\fi",
            ["Text."],
            [("condition_undecided", None, "\\ifpreprint")] * 2 + [("group_not_closed", None, "\\begin{center}"), ("command_skipped", None, "\\end{center}")],
        ),
        (  # the end of an environment whose begin is in a branch that is gone
            "\\newif\\ifa\\newcommand{\\e}{\\fi}\\ifa Aa\\begin{center}Bb\\else Cc\\e\\end{center} Dd.", ["Cc Dd."], [("command_skipped", None, "\\end{center}")],
        ),
        (
            "\\newtheorem{thm}{Theorem \\textcolor{red}{X}}\\begin{thm}Body\\end{thm}", ["Theorem X 1 Body"],
            [("colour_lost", None, "\\textcolor")],
        ),
        (
            "\\begin{tabular}{\\ifpdf l\\fi l}a & 1\\end{tabular}", ["a | 1"],
            [("condition_undecided", None, "\\ifpdf")],
        ),
        (  # a way to hide a text
            "\\newif\\ifa\\atrue\\newcommand{\\hide}[1]{\\ifa\\setbox0\\hbox{#1}\\else#1\\fi}\\hide{Name}Aa \\setbox1=\\vbox to 2cm{Bb}", ["Aa"],
            [("command_skipped", None, "\\setbox0\\hbox{Name}"), ("command_skipped", None, "\\setbox1=\\vbox to 2cm{Bb}")],
        ),
        (
            "Aa\\footnotetext{Note without a mark.}.", ["Aa.", "Note without a mark."], [("command_skipped", None, "\\footnotetext")],
        ),
        (
            "\\SI{9}{\\foo\\second} and {\\color{red} red} and \\color{blue}{blue}.",
            ["9 foo s and red and blue."],
            [("unit_unknown", None, "\\foo"), ("colour_lost", None, "\\color")],
        ),
        (
            "$\\text{a \\textbf{b} \\small c}$ \\ce{CO2} \\smash{low} \\renewcommand{\\figurename}{Fig.}.",
            ["a b c CO2 low ."],
            [("command_skipped", None, x) for x in ("\\textbf", "\\ce", "\\smash", "\\renewcommand{\\figurename}")],
        ),
        (
            "\\begin{algorithm}\\caption*{Plain}\\begin{algorithmic}\\State a\\label{x}\\end{algorithmic}\\end{algorithm}"
            "\\begin{algorithm}\\caption{Next}\\label{n}\\end{algorithm}\\ref{x}, \\ref{n}",
            None,
            [("environment_as_source", "algorithm", None), ("environment_as_source", "algorithm", None), ("reference_unresolved", None, None)],
        ),
    ],
)
def test_what_word_cannot_show_has_one_entry(tmp_path: Path, body: str, expected: list[str] | None, entries: list) -> None:
    warnings, _, _, data = exported(tmp_path, "ZZZ\n\n" + body + "\n\nZZZ\n")
    shown = lines(data)
    if expected is None:
        assert [shown[0], shown[2], shown[-1]] == ["Plain", "Algorithm 1: Next", "??, 1"]
    else:
        assert shown == expected
    assert sorted(map(str, warned(warnings, *ALL_LOST, "colour_lost", "theorem_of_template", "environment_as_source"))) == sorted(map(str, entries))


def test_what_the_template_decides_shows_both_texts(tmp_path: Path) -> None:
    """A group behind ``\\if1\\blind`` is a text, not an argument of ``\\blind``; what the paper provides may have another text in the PDF."""
    body = "ZZZ\n\n\\if1\\blind{Ada.}\\fi\\if0\\blind{Nobody.}\\fi\n\n\\providecommand{\\mode}{anon}\\ifthenelse{\\equal{\\mode}{final}}{Bob.}{Nobody.}\n\n\\providecommand{\\lab}{Our lab}\\lab.\n\nZZZ\n"
    prepared = sample(tmp_path, language="en", style_body=body)
    prepared.generated["main.tex"] = "\\documentclass{article}\\usepackage{own}\\newcommand{\\blind}{0}\\begin{document}\\input{sections/introduction}\\end{document}"
    prepared.template_files = {"own.sty": "\\newcommand{\\mode}{final}\\newcommand{\\lab}{The lab of Ada}"}
    result, data = export(prepared, timeout_s=60)
    assert data is not None and lines(data) == ["Ada.Nobody.", "Bob.Nobody.", "Our lab."]
    entries = [(w.code, w.token) for w in result.warnings if w.code in ALL_LOST]
    assert entries == [("condition_undecided", "\\if"), ("condition_undecided", "\\if"), ("condition_undecided", "\\ifthenelse"), ("macro_not_expanded", "\\lab")]


def test_a_reference_that_leads_back_to_itself_ends(tmp_path: Path) -> None:
    body = "ZZZ\n\n\\begin{equation}a\\tag{\\ref{y}}\\label{x}\\end{equation}\n\\begin{equation}b\\tag{\\ref{x}}\\label{y}\\end{equation}\n\\section{On \\ref{zz}}\\label{s}\n\n\\eqref{x}, \\nameref{s}.\n\nZZZ\n"
    warnings, _, _, data = exported(tmp_path, body)
    assert lines(data) == ["a (??)", "b (??)", "1On ??", "(??), On ??."]
    unresolved = [w for w in warnings if w.code == "reference_unresolved"]
    assert [w.line for w in unresolved] == [3, 4, 5, 7, 7] and unresolved[-1].key == "zz"


def test_chinese_lines_join_without_a_space(tmp_path: Path) -> None:
    body = "ZZZ\n\n中文——\n破折号……\n省略，\\begin{lemma}甲\\label{l}\\end{lemma}见\\cref{l}。\\begin{enumerate}\\item 乙\\label{i}\\end{enumerate}见\\cref{i}。\n\nZZZ\n"
    prepared = sample(tmp_path, language="zh-CN", style_body=body)
    _, data = export(prepared, timeout_s=60)
    assert data is not None
    assert lines(data) == ["中文——破折号……省略，", "引理 1 甲", "见引理 1。", "*乙", "见第 1 项。"]


def test_a_table_without_rows_leaves_only_its_title(tmp_path: Path) -> None:
    body = "\\begin{table}\\caption{Cap}\\begin{tabular}{l}\\toprule\\bottomrule\\end{tabular}\\end{table}\\begin{tabular}{l}\\hline\\end{tabular}\n"
    _, text, document, _ = exported(tmp_path, body)
    assert "Table 1: Cap" in text and "<w:tbl>" not in document


def test_what_a_definition_that_cannot_be_read_leaves_does_not_stop_the_export(tmp_path: Path) -> None:
    warnings, text, _, _ = exported(tmp_path, "\\newcommand{\\m}[1]{}\\renewcommand{\\m}[1]{\\ifx\\empty#1\\empty\\else\\fi}\\m{\\renewcommand{\\m}[1]{#1}}Words\\#.\n")
    assert "Words#." in text and warned(warnings, "condition_undecided")


def test_a_group_open_at_the_end_does_not_stop_the_export(tmp_path: Path) -> None:
    body = "ZZZ\n\n\\section{One}\nWords.\n\n{\\small Small text.\n\n\\section{Two}\\label{t} More [@en] \\ref{t}.\n\nZZZ\n"
    warnings, _, _, data = exported(tmp_path, body)
    assert lines(data) == ["1One", "Words.", "Small text.", "2Two", "More (Smith et al. 2024) 2."]
    found = [(w.code, w.token, w.file, w.line) for w in warnings if w.code in ALL_LOST]
    assert found == [("group_not_closed", "{", "papers/W0001/sections/introduction.tex", 6)]


def test_an_environment_without_its_end_ends_with_what_is_around_it(tmp_path: Path) -> None:
    body = "ZZZ\n\n\\begin{quote}\n\\begin{center}One\\end{quote}\nTwo\n\nZZZ\n\\begin{itemize}\n\\item a\n"
    warnings, text, _, data = exported(tmp_path, body)
    assert lines(data) == ["One", "Two"] and "ZZZ\na" in text
    assert [(w.token, w.line) for w in warnings if w.code in ALL_LOST] == [("\\begin{center}", 4), ("\\begin{itemize}", 8)]


@pytest.mark.parametrize(
    ("body", "expected", "lost"),
    [
        (
            "\\newtheorem{inn}{Theorem}\\newenvironment{thmx}[1][]{\\ifx\\relax#1\\relax\\inn\\else\\inn[#1]\\fi}{\\endinn}\n\\begin{thmx}\\label{a}One.\\end{thmx}\n\\begin{thmx}[Name]Two.\\end{thmx}\n\nSee \\ref{a}.",
            ["Theorem 1 One.", "Theorem 2 (Name) Two.", "See 1."],
            [],
        ),
        (
            "\\newenvironment{bigc}{\\center\\Large}{\\endcenter}\n\\begin{bigc}Words\\end{bigc}\n\\begin{table}\\flushleft\\caption{C}\\begin{tabular}{l}x\\end{tabular}\\end{table}\\begin{flushleft}L\\end{flushleft}\\flushleft K\\endflushleft",
            ["Words", "Table 1: C", "x", "L", "K"],
            [("command_skipped", "\\flushleft")],
        ),
        (
            "\\newtheorem{inn}{Theorem}\\newenvironment{thmx}[1][]{\\ifnum\\value{page}>1 \\begin{inn}\\else\\begin{inn}[#1]\\fi}{\\end{inn}}\n\\begin{thmx}\\label{a}One.\\end{thmx}\n\nSee \\ref{a}.",
            ["Theorem 1", "Theorem 1 One.", "See 1."],
            [("condition_undecided", "\\ifnum"), ("group_not_closed", "\\begin{inn}")],
        ),
        (
            "\\ifthenelse{\\isodd{\\value{page}}}{\\begin{quote}\\bfseries}{\\begin{quote}\\itshape}One.\\end{quote} Two \\ifthenelse{\\value{page}>1}{three}{[four]} five.\\begin{figure}\\subfigure[S][Long]{X}\\caption{M}\\end{figure}",
            ["One.", "Two three[four] five.", "X", "(a) Long", "Figure 1: M"],
            [("condition_undecided", "\\ifthenelse"), ("group_not_closed", "\\begin{quote}"), ("condition_undecided", "\\ifthenelse")],
        ),
        (
            "\\ifshortpaper\\begin{figure*}\\else\\begin{figure}\\fi X\\caption{C}\\label{a}\\ifshortpaper\\end{figure*}\\else\\end{figure}\\fi\n\nSee \\ref{a}.",
            ["X", "Figure 1: C", "See 1."],
            [("condition_undecided", "\\ifshortpaper"), ("group_not_closed", "\\begin{figure*}"), ("condition_undecided", "\\ifshortpaper"), ("command_skipped", "\\end{figure*}")],
        ),
        (
            "\\begin{figure}X\\ifbool{wide}{\\caption{One}}{\\caption{Two}}\\label{a}\\end{figure}\n\nSee \\ref{a}.",
            ["X", "Figure 1: One", "Figure 1: Two", "See 1."],
            [("condition_undecided", "\\ifbool")],
        ),
    ],
    ids=[
        "a title it may not have", "a command beside its end", "both branches of a condition nobody can decide", "branches that are arguments",
        "a switch of a class", "a condition of etoolbox",
    ],
)
def test_environments_begun_by_commands_and_in_branches(tmp_path: Path, body: str, expected: list[str], lost: list[tuple[str, str]]) -> None:
    warnings, _, _, data = exported(tmp_path, f"ZZZ\n\n{body}\n\nZZZ\n")
    assert lines(data) == expected
    assert [(w.code, w.token.strip()) for w in warnings if w.code in ALL_LOST] == lost


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("\\begin{list}{@}{}\\item X\\end{list}", ["AB X"]),
        ("\\newtheorem{thm}{@}\\begin{thm}X\\end{thm}", ["AB 1 X"]),
        ("\\section[@]{X}\\label{a}\\nameref{a}", ["1X", "AB"]),
        ("\\begin{enumerate}[label*=@\\arabic*]\\item\\label{a}X\\end{enumerate}\\ref{a}", ["*AB1 X", "AB1"]),
        ("\\begin{lstlisting}[caption={@}]\nx\n\\end{lstlisting}", ["Listing 1: AB", "\\begin{lstlisting}[caption={\\iftoggle{x}{A}{B}}]/x/\\end{lstlisting}"]),
        ("\\begin{tabular}{>{@}l}X\\end{tabular}", ["ABX"]),
    ],
    ids=["label of a list", "title of a theorem", "short title", "label of the items", "caption of a listing", "column"],
)
def test_a_condition_nobody_can_decide_in_a_text_that_is_kept_for_later(tmp_path: Path, body: str, expected: list[str]) -> None:
    """What stands elsewhere than where it is written is a copy of the text, with the private characters of the condition."""
    _, _, _, data = exported(tmp_path, "ZZZ\n\n" + body.replace("@", "\\iftoggle{x}{A}{B}") + "\n\nZZZ\n")
    assert lines(data) == expected


def test_a_condition_nobody_can_decide_prints_both_texts_and_never_stops_the_export(tmp_path: Path) -> None:
    """Pandoc refuses ``\\iftoggle`` of a toggle it does not know, and takes a brace, a bracket or a number behind a switch for its argument."""
    bodies = [f"A{n} \\{name}{'{x}' * count}{{ one}}{{ two}} B" for n, (name, count) in enumerate(sorted(CHOICES.items()))]
    switches = ["\\ifpdf 2026\\else [a]\\fi", "\\ifpdf{\\itshape b}\\else{c}\\fi", "\\ifxetex *\\else -1\\fi", "\\ifnum\\value{page}=1{d}\\else e\\fi", "\\ifcase\\value{page} f\\or g\\else h\\fi"]
    warnings, _, _, data = exported(tmp_path, "\n\n".join(["ZZZ", *bodies, *(f"S \\textbf{{{switch}}} E" for switch in switches), "ZZZ\n"]))
    decided = {**dict.fromkeys(("ifblank", "ifstrempty", "IfBlankTF", "ifdefempty"), " two"), **dict.fromkeys(("notblank", "ifstrequal", "IfStrEq"), " one")}
    texts = [f"A{n}{decided.get(name, ' one two')} B" for n, name in enumerate(sorted(CHOICES))]
    assert lines(data) == [*texts, "S 2026[a] E", "S bc E", "S *-1 E", "S de E", "S fgh E"]
    assert [(w.code, w.token) for w in warnings if w.code in ALL_LOST] == [("condition_undecided", "\\" + name) for name in sorted(CHOICES) if name not in decided] + [
        ("condition_undecided", token) for token in ("\\ifpdf", "\\ifpdf", "\\ifxetex", "\\ifnum", "\\ifcase")
    ]


def test_entries_in_a_long_argument_have_their_own_lines(tmp_path: Path) -> None:
    body = "\\newcommand{\\rev}[1]{\\textbf{#1}}\n\\rev{One\ntwo \\foo\nthree\nfour \\baz\nfive} six \\qux\nseven \\quux\n"
    warnings, _, _, _ = exported(tmp_path, body)
    assert [(w.token.strip(), w.line) for w in warnings if w.code == "command_skipped"] == [("\\foo", 3), ("\\baz", 5), ("\\qux", 6), ("\\quux", 7)]


def test_the_caption_above_the_parts_of_a_table_keeps_its_style(tmp_path: Path) -> None:
    _, _, document, _ = exported(tmp_path, "\\begin{table}\\caption{Main.}" + PARTS + "\\end{table}\n")
    paragraph = next(p for p in re.findall(r"<w:p>.*?</w:p>", document, re.S) if "Main." in p)
    assert '<w:pStyle w:val="TableCaption"' in paragraph and document.count("Main.") == 1
