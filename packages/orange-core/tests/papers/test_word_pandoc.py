from __future__ import annotations

import base64
import io
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from orange_core.literature.library import LibraryEntry
from orange_core.papers import worddoc
from orange_core.papers.aiuse import Disclosure
from orange_core.papers.build import Prepared
from orange_core.papers.cite import CiteReport
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import BibConfig
from orange_core.papers.values import ValuesResult
from orange_core.papers.word import export
from orange_core.papers.worddoc import docx_text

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
        "\\ref{item:one} \\pageref{item:one}\n"
        "\\includegraphics[trim=1 2 3 4]{figures/result.png}\n"
    )
    prepared = sample(tmp_path, style_body=body)
    result, data = export(prepared, timeout_s=60)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    assert data is not None
    codes = {issue.code for issue in result.warnings}
    assert {"command_skipped", "text_missing", "math_as_tex", "environment_as_source", "reference_unresolved", "page_reference", "figure_option_ignored"} <= codes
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
    assert "编号 1(a)；2；3；附录 A。" in text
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
    for expected in ("Figure 1: Left mini", "Figure 2: Right mini", "(a) sub one", "(b) sub two", "(1a)", "See 1(a)."):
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
    assert [detail for _, detail, _ in warned(warnings, "text_missing")] == ["very distinctive vanished words"]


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
