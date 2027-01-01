"""How the finished .docx looks: the pictures, the parts of a figure, the tables, the braces and the page."""

from __future__ import annotations

import io
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.etree.ElementTree import Element

import pytest
from orange_core.papers.word import find_pandoc
from orange_core.papers.worddoc import build_reference_docx, check_reference_docx

from .test_word_pandoc import IMG, M, W, exported, warned

pytestmark = pytest.mark.needs_pandoc
TEXT = 9072  # twips: the width of the text on our page
EMU = 635  # to a twip


def w(tag: str) -> str:
    return "/".join(f"{{{W}}}{part}" for part in tag.split("/"))


def m(tag: str) -> str:
    return "/".join(f"{{{M}}}{part}" for part in tag.split("/"))


def words(element: Element) -> str:
    return "".join(node.text or "" for node in element.iter() if node.tag in (w("t"), m("t")))


def style(paragraph: Element) -> str:
    found = paragraph.find(w("pPr/pStyle"))
    return "" if found is None else found.get(w("val"), "")


def finished(tmp_path: Path, body: str, **options: object) -> tuple[Element, bytes]:
    warnings, _, document, data = exported(tmp_path, body + "\n", **options)
    assert not warned(warnings, "text_missing", "command_skipped", "figure_missing", "figure_option_ignored")
    assert check_reference_docx(data) is None
    assert "orange-table-" not in document and "orange-label-" not in document
    return ElementTree.fromstring(document.encode()), data


def widths(root: Element, text: int = TEXT) -> list[float]:
    """The widths of the pictures as shares of the text."""
    return [round(int(node.get("cx", 0)) / EMU / text, 3) for node in root.iter() if node.tag.endswith("}extent")]


def pandoc_reference() -> bytes:
    return subprocess.run([find_pandoc().path, "--print-default-data-file", "reference.docx"], capture_output=True, check=True).stdout


def patched(data: bytes, part: str, old: str, new: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            body = source.read(info)
            if info.filename == part:
                assert old.encode() in body
                body = body.replace(old.encode(), new.encode(), 1)
            target.writestr(info, body)
    return output.getvalue()


def part(width: str, title: str = "Part") -> str:
    return f"\\begin{{subfigure}}[b]{{{width}}}\\centering{IMG}\\caption{{{title}}}\\end{{subfigure}}"


TWO_PARTS = "\\begin{figure}\\centering" + part("0.4\\linewidth", "Left\\label{l}") + "\\hfill\n" + part("0.3\\linewidth", "Right") + "\\caption{Both}\\label{f}\\end{figure}"


# ---- pictures and their parts


def test_parts_are_as_wide_as_in_the_pdf_and_side_by_side_without_rules(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, TWO_PARTS + " \\ref{l} \\ref{f}")
    assert all(node.get(f"dist{side}") == "0" for node in root.iter() if node.tag.endswith("}inline") for side in "TBLR")
    assert widths(root) == [0.4, 0.3]
    (table,) = root.iter(w("tbl"))
    (row,) = table.iterfind(w("tr"))
    assert [words(cell) for cell in row.iterfind(w("tc"))] == ["(a) Left", "(b) Right"]
    assert {border.get(w("val")) for border in table.find(w("tblPr/tblBorders"))} == {"nil"}
    assert sum(int(column.get(w("w"), 0)) for column in table.iterfind(w("tblGrid/gridCol"))) == TEXT
    assert all(p.find(w("pPr/keepNext")) is not None for p in table.iter(w("p")))  # stays with the title below
    assert {mark.get(w("name")) for mark in root.iter(w("bookmarkStart"))} >= {"l", "f"}


@pytest.mark.parametrize(
    ("body", "expected", "rows"),
    [
        ("\\begin{minipage}{0.45\\linewidth}" + IMG + "\\end{minipage}\\hfill\\begin{minipage}{0.45\\linewidth}" + IMG + "\\end{minipage}", [0.45, 0.45], [2]),
        ("\\subfloat[A]{\\includegraphics[width=0.45\\linewidth]{figures/result.png}}\\hfil\\subfloat[B]{\\includegraphics[width=0.35\\linewidth]{figures/result.png}}", [0.45, 0.35], [2]),
        ("\\begin{tabular}{cc}" + ("\\includegraphics[width=0.45\\linewidth]{figures/result.png}&" * 2)[:-1] + "\\end{tabular}", [0.45, 0.45], [2]),
        ((part("0.48\\linewidth") + "\n") * 3, [0.48] * 3, [2]),  # the third stands below the table
        ((part("\\linewidth") + "\n\n") * 2, [1, 1], []),  # one below the other: no table
        (part("0.6\\linewidth") * 2, [0.5, 0.5], [2]),  # over the margin in the PDF: made to fit
        ("\\begin{minipage}{0.4\\linewidth}" + IMG + "\\end{minipage}\\hfill\\begin{minipage}{0.5\\linewidth}Words beside it.\\end{minipage}", [0.4], [2]),
    ],
    ids=["minipages", "subfloat", "tabular", "two rows", "stacked", "too wide", "text beside"],
)
def test_pictures_of_a_float(tmp_path: Path, body: str, expected: list[float], rows: list[int]) -> None:
    root, _ = finished(tmp_path, "\\begin{figure}\\centering" + body + "\\caption{Both}\\end{figure}")
    assert widths(root) == [pytest.approx(x, abs=0.002) for x in expected]
    if len(expected) > 1:
        assert [len(row.findall(w("tc"))) for row in root.iter(w("tr"))] == rows
        assert not [border for borders in root.iter(w("tblBorders")) for border in borders if border.get(w("val")) != "nil"]


@pytest.mark.parametrize("end", ["\\\\[2mm]", "\\\\*[1ex]", "\\\\ [-.5\\baselineskip]", "\\\\[\\smallskipamount]", "\\\\"])
def test_the_length_behind_the_end_of_a_row_of_parts_is_no_text(tmp_path: Path, end: str) -> None:
    row = (part("0.4\\linewidth") + "\\hfill\n") * 2
    commands = "\\subfloat[A]{" + IMG + "}" + end + "\n\\subfloat[B]{" + IMG + "}"
    root, _ = finished(tmp_path, f"\\begin{{figure}}{row}{end}\n{row}\\caption{{Four}}\\end{{figure}}\\begin{{figure}}{commands}\\caption{{Two}}\\end{{figure}}")
    assert [words(p) for p in root.iter(w("p")) if re.search(r"[]\[]|\d(?:mm|ex)|skip", words(p))] == []
    assert [len(row.findall(w("tc"))) for row in root.iter(w("tr"))] == [2, 2]


def blocks(root: Element) -> list[str]:
    """The styles of the paragraphs and tables between "Start." and "End."."""
    body = [element for element in root.find(w("body")) if element.tag in (w("p"), w("tbl"))]
    first, last = (next(n for n, element in enumerate(body) if words(element) == word) for word in ("Start.", "End."))
    return [element.find(w("tblPr/tblStyle")).get(w("val")) if element.tag == w("tbl") else style(element) for element in body[first + 1 : last]]


@pytest.mark.parametrize(
    ("parts", "table"),
    [
        (part("0.4\\linewidth") + "\\hfill\n" + part("0.4\\linewidth"), "FigureTable"),
        ("\\begin{tabular}{cc}" + IMG.replace("\\linewidth", "4cm") + "&" + IMG.replace("\\linewidth", "4cm") + "\\end{tabular}", "Table"),
    ],
    ids=["parts", "tabular"],
)
def test_two_tables_that_meet_stay_two(tmp_path: Path, parts: str, table: str) -> None:
    data = "\\begin{table}\\caption{T}\\begin{tabular}{l}a\\end{tabular}\\end{table}\n"
    root, _ = finished(tmp_path, "Start.\n\n" + data + "\\begin{figure}" + parts + "\\caption{F}\\end{figure}\n" + data + "End.")
    assert blocks(root) == ["TableCaption", "Table", "", table, "ImageCaption", "TableCaption", "Table"]


DATA = "\\begin{tabular}{l}a\\end{tabular}"


@pytest.mark.parametrize(
    "parts",
    [
        part("0.6\\linewidth") + "\\\\\n" + part("0.6\\linewidth"),
        IMG + "\n\n" + IMG,
        "\\begin{minipage}{0.4\\linewidth}\\captionof{table}{U}" + DATA + "\\end{minipage}\\hfill\n\\begin{minipage}{0.4\\linewidth}" + IMG + "\\end{minipage}",
    ],
    ids=["parts", "bare", "beside a table"],
)
def test_pictures_one_below_the_other_look_like_a_single_one(tmp_path: Path, parts: str) -> None:
    root, _ = finished(tmp_path, "\\begin{table}\\caption{T}" + DATA + "\\end{table}\\begin{figure}" + parts + "\\caption{F}\\end{figure}\\begin{figure}" + IMG + "\\caption{G}\\end{figure}")
    pictures = [style(p) for p in root.iter(w("p")) if any(node.tag.endswith("}inline") for node in p.iter())]
    assert len(pictures) > 1 and set(pictures) == {"CaptionedFigure"}  # with space above: not on the rule of the table


def test_a_table_of_pictures_keeps_its_style_and_loses_only_the_rules_of_it(tmp_path: Path) -> None:
    pictures = "&".join(["\\includegraphics[width=0.4\\linewidth]{figures/result.png}"] * 2)
    figure = "\\begin{figure}\\centering\\begin{tabular}{cc}" + pictures + "%s\\end{tabular}\\caption{Both}\\end{figure}"
    root, _ = finished(tmp_path, figure % "\\\\One&Two" + figure % "\\\\\\midrule One&Two")
    plain, ruled = root.iter(w("tbl"))
    assert [table.find(w("tblPr/tblStyle")).get(w("val")) for table in (plain, ruled)] == ["Table", "Table"]
    assert {border.get(w("val")) for border in plain.find(w("tblPr/tblBorders"))} == {"nil"}
    assert ruled.find(w("tblPr/tblBorders")) is None  # rules of its own: a table like any other


def test_the_alignment_of_a_cell_is_written_once(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\begin{tabular}{lcr}\\toprule A&B&C\\\\\\midrule 1&2&3\\\\\\bottomrule\\end{tabular}")
    looks = list(root.iter(w("pPr")))
    assert [len({child.tag for child in look}) for look in looks] == [len(look) for look in looks]
    assert [p.find(w("pPr/jc")).get(w("val")) for p in root.find(".//" + w("tbl")).iter(w("p"))] == ["left", "center", "right"] * 2


def test_the_cut_of_a_picture_is_a_cut_in_word(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\includegraphics[trim=500 0 500 250,clip,width=0.5\\linewidth]{figures/result.png}")
    assert widths(root) == [0.5]
    (cut,) = (node for node in root.iter() if node.tag.endswith("}srcRect"))
    assert cut.attrib == {"l": "25000", "t": "50000", "r": "25000"}


@pytest.mark.parametrize("which", ["pandoc", "aligned"])
def test_a_reference_document_of_the_user_keeps_its_styles(tmp_path: Path, which: str) -> None:
    reference = pandoc_reference()
    if which == "aligned":
        reference = patched(reference, "word/styles.xml", '<w:tblInd w:w="0" w:type="dxa" />', '<w:jc w:val="right"/><w:tblInd w:w="0" w:type="dxa" />')
    body = TWO_PARTS + "\\begin{table}\\centering\\caption{T}\\begin{tabular}{ll}\\toprule A&B\\\\\\midrule 1&2\\\\\\bottomrule\\end{tabular}\\end{table}"
    root, data = finished(tmp_path, body, reference_doc=reference)
    parts, table = root.iter(w("tbl"))
    assert {border.get(w("val")) for border in parts.find(w("tblPr/tblBorders"))} == {"nil"}
    assert (table.find(w("tblPr/jc")) is None) == (which == "aligned")  # where the style says it, the style decides
    assert widths(root, 8640) == [0.4, 0.3]  # it names no page: Word takes Letter with its margins
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert 'w:styleId="FigureTable"' not in archive.read("word/styles.xml").decode()


# ---- tables


HEAD = "\\toprule &\\multicolumn{2}{c}{Both}\\\\\\cmidrule(lr){2-3} A&B&C\\\\\\midrule 1&2&3\\\\\\midrule 4&5&6\\\\\\bottomrule"


def below(row: Element) -> list[str]:
    return ["" if (rule := cell.find(w("tcPr/tcBorders/bottom"))) is None else rule.get(w("val"), "") for cell in row.iterfind(w("tc"))]


def test_a_table_is_centred_and_its_head_has_its_rules(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\begin{table}\\caption{T}\\begin{tabular}{lcc}" + HEAD + "\\end{tabular}\\end{table}")
    (table,) = root.iter(w("tbl"))
    assert table.find(w("tblPr/jc")).get(w("val")) == "center"
    rows = table.findall(w("tr"))
    assert [row.find(w("trPr/tblHeader")) is not None for row in rows] == [True, True, False, False]
    assert [below(row) for row in rows] == [["nil", "single"], ["single"] * 3, ["single"] * 3, [""] * 3]
    assert all(row.find(w("trPr/cantSplit")) is not None for row in rows)
    kept = [all(p.find(w("pPr/keepNext")) is not None for p in row.iter(w("p"))) for row in rows]
    assert kept == [True, True, True, False]


@pytest.mark.parametrize(
    ("rows", "heads", "rules"),
    [
        ("\\toprule A&B\\\\\\midrule 1&2\\\\3&4\\\\\\bottomrule", 1, []),  # the style draws it
        ("\\hline A&B\\\\\\hline 1&2\\\\\\hline 3&4\\\\\\hline", 1, [2]),
        ("\\toprule A&B\\\\1&2\\\\\\midrule 3&4\\\\\\bottomrule", None, [2]),  # two groups of rows, not a head of two
    ],
)
def test_rules_between_rows(tmp_path: Path, rows: str, heads: int | None, rules: list[int]) -> None:
    root, _ = finished(tmp_path, "\\begin{table}\\caption{T}\\begin{tabular}{ll}" + rows + "\\end{tabular}\\end{table}")
    (table,) = root.iter(w("tbl"))
    found = [n for n, row in enumerate(table.iterfind(w("tr")), 1) if set(below(row)) == {"single"}]
    assert found == rules
    assert heads is None or sum(row.find(w("trPr/tblHeader")) is not None for row in table.iterfind(w("tr"))) == heads


def test_the_notes_of_a_table_have_a_style(tmp_path: Path) -> None:
    table = "\\begin{tabular}{l}a\\end{tabular}"
    root, data = finished(tmp_path, "\\begin{table}\\caption{T}" + table + "\\\\{\\footnotesize Note: made up.}\\end{table}\\begin{table}\\caption{U}" + table + "\n\nOne.\n\nTwo.\\end{table}Text.")
    notes = [(words(p), (jc := p.find(w("pPr/jc"))) is not None and jc.get(w("val"))) for p in root.iter(w("p")) if style(p) == "TableNote"]
    assert notes == [("Note: made up.", "center"), ("One.", False), ("Two.", False)]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.read("word/styles.xml").decode().count('w:styleId="TableNote"') == 1


def subtable(title: str, *, above: bool) -> str:
    return "\\begin{subtable}{0.4\\linewidth}\\centering" + title * above + "\\begin{tabular}{l}a\\end{tabular}" + title * (not above) + "\\end{subtable}"


@pytest.mark.parametrize("space", ["\\hfill\n", "\n\\quad\n", "\\\\[2mm]\n", "\n\n"])
@pytest.mark.parametrize("above", [True, False])
def test_the_titles_of_sub_tables_are_alike(tmp_path: Path, above: bool, space: str) -> None:
    one, two = (subtable(f"\\caption{{{title}}}\\label{{{title}}}", above=above) for title in ("One", "Two"))
    root, _ = finished(tmp_path, "Start.\n\n\\begin{table}\\caption{T}" + one + space + two + "\n\n{\\small Note.}\\end{table}End.\n\nSee \\ref{One} and \\ref{Two}.")
    title = "TableCaption" if above else "ImageCaption"
    assert blocks(root) == ["TableCaption", *([title, "Table"] if above else ["Table", title]) * 2, "TableNote"]
    parts = {words(p): p for p in root.iter(w("p"))}
    assert {style(parts["(a) One"]), style(parts["(b) Two"])} == {title}
    assert parts["Note."].find(w("pPr/jc")).get(w("val")) == "center"
    assert all(p.find(w("pPr/keepNext")) is not None for table in root.iter(w("tbl")) for p in table.iter(w("p"))) or above
    assert {mark.get(w("name")) for mark in root.iter(w("bookmarkStart"))} >= {"One", "Two"}


# ---- formulas, lists and proofs


@pytest.mark.parametrize(
    ("formula", "sign", "place", "label"),
    [
        ("\\underbrace{a+b}_{\\text{two}}", "⏟", "bot", "two"),
        ("\\underbrace{a+b}", "⏟", "bot", None),
        ("\\overbrace{a+b}^{n}", "⏞", "top", "n"),
        ("\\overbrace{a+b}", "⏞", "top", None),
        ("\\underbracket{a+b}_{n}", "⎵", "bot", "n"),
    ],
)
def test_a_brace_spans_its_formula(tmp_path: Path, formula: str, sign: str, place: str, label: str | None) -> None:
    root, _ = finished(tmp_path, "\\[ x = " + formula + " \\]")
    (group,) = root.iter(m("groupChr"))
    assert [(node.tag, node.get(m("val"))) for node in group.find(m("groupChrPr"))] == [
        (m("chr"), sign), (m("pos"), place), (m("vertJc"), "top" if place == "bot" else "bot")]  # fmt: skip
    assert words(group.find(m("e"))) == "a+b" and sign not in words(root)
    limits = [*root.iter(m("limLow")), *root.iter(m("limUpp"))]
    assert [words(limit.find(m("lim"))) for limit in limits] == ([label] if label else [])
    assert all(limit.find(m("e")).find(m("groupChr")) is group for limit in limits)


def test_a_limit_below_a_word_is_no_brace(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\[ \\min_{x} f(x) \\]")
    assert not list(root.iter(m("groupChr"))) and len(list(root.iter(m("limLow")))) == 1


def test_an_item_with_a_label_of_its_own_has_no_bullet(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\begin{enumerate}[label=(\\roman*)]\\item[(A)] One.\\item[(B)] Two.\\end{enumerate}\\begin{itemize}\\item Three.\\end{itemize}")
    lists = {words(p): p.find(w("pPr/numPr/numId")).get(w("val")) for p in root.iter(w("p")) if p.find(w("pPr/numPr")) is not None}
    assert {text: number == "1000" for text, number in lists.items()} == {"(A) One.": True, "(B) Two.": True, "Three.": False}


def test_the_report_does_not_name_the_marks_of_a_table(tmp_path: Path) -> None:
    table = "\\begin{tabular}{ll}\\toprule A&B\\\\\\midrule 1&2\\\\\\midrule 3&4\\\\\\bottomrule\\end{tabular}"
    warnings, _, _, _ = exported(tmp_path, "\\newsavebox{\\mybox}\\sbox{\\mybox}{" + table + "}\n\nText.\n")
    (skipped,) = [issue for issue in warnings if issue.code == "command_skipped" and "tabular" in (issue.token or "")]
    assert "A&B" in skipped.token.replace(" ", "")
    assert not [issue for issue in warnings if "orange-" in f"{issue.token} {issue.detail} {issue.message}"]


@pytest.mark.parametrize(("end", "own_line"), [("It is easy.", False), ("\\[ a = b \\]", True), ("\\begin{itemize}\\item Last.\\end{itemize}", True)])
def test_the_box_at_the_end_of_a_proof(tmp_path: Path, end: str, own_line: bool) -> None:
    root, _ = finished(tmp_path, "\\begin{proof}First.\n\n" + end + "\\end{proof}")
    (box,) = (p for p in root.iter(w("p")) if "□" in words(p))
    assert (words(box) == "□") == own_line
    if own_line:
        assert box.find(w("pPr/jc")).get(w("val")) == "right"
    else:
        assert box.find(w("pPr/tabs/tab")).attrib == {w("val"): "right", w("pos"): str(TEXT)}


def test_a_tie_in_the_note_of_a_citation_is_a_space(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "See [@en, Sec.~3] and [@conf, p. 12].")
    cited = next(words(p) for p in root.iter(w("p")) if words(p).startswith("See"))
    assert "~" not in cited and "sec.\u00a03" in cited.lower() and "12" in cited, ascii(cited)


# ---- the document


def test_the_page_and_the_mode_of_the_file(tmp_path: Path) -> None:
    root, data = finished(tmp_path, "Text.")
    size = next(root.iter(w("pgSz")))
    assert (size.get(w("w")), size.get(w("h"))) == ("11906", "16838")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        settings = ElementTree.fromstring(archive.read("word/settings.xml"))
        links = archive.read("word/_rels/document.xml.rels").decode()
        footer = archive.read("word/footer1.xml").decode()
    modes = [node.get(w("val")) for node in settings.iter(w("compatSetting")) if node.get(w("name")) == "compatibilityMode"]
    assert modes == ["15"]
    reference = next(root.iter(w("footerReference")))
    assert f'Id="{next(value for key, value in reference.attrib.items() if key.endswith("}id"))}"' in links and "footer1.xml" in links
    assert " PAGE " in footer


def test_the_reference_document_of_pandoc_is_patched_once() -> None:
    first = build_reference_docx(pandoc_reference(), "en")
    assert build_reference_docx(first, "en") == first
    assert check_reference_docx(first) is None
