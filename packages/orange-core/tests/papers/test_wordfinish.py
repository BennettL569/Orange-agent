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


def finished(tmp_path: Path, body: str, *, reported: tuple[str, ...] = (), **options: object) -> tuple[Element, bytes]:
    warnings, _, document, data = exported(tmp_path, body + "\n", **options)
    assert {issue[0] for issue in warned(warnings, "text_missing", "command_skipped", "figure_missing", "figure_option_ignored")} == set(reported)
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


def picture(width: str) -> str:
    return f"\\includegraphics[width={width}]{{figures/result.png}}"


def grid(table: Element) -> list[int]:
    return [int(column.get(w("w"), 0)) for column in table.iterfind(w("tblGrid/gridCol"))]


@pytest.mark.parametrize(
    ("width", "count", "space"),
    [(".33", 3, "\\hfill\n"), (".25", 4, "\\hfill\n"), (".5", 2, "\\hfill "), (".245", 4, "\\hfill\n"), (".195", 5, "\\hfill\n"), (".24", 4, "\n")],
)
def test_what_fills_a_line_of_the_pdf_fills_one_in_word(tmp_path: Path, width: str, count: int, space: str) -> None:
    boxes = space.join([part(width + "\\linewidth")] * count)
    parts, _ = finished(tmp_path, "\\begin{figure}\\centering" + boxes + "\\caption{All}\\end{figure}")
    assert [len(row.findall(w("tc"))) for row in parts.iter(w("tr"))] == [count]
    assert widths(parts) == [pytest.approx(float(width), abs=0.002)] * count
    bare, _ = finished(tmp_path, "\\begin{figure}\\centering" + space.join([picture(width + "\\linewidth")] * count) + "\\caption{All}\\end{figure}")
    (line,) = (p for p in bare.iter(w("p")) if "}inline" in "".join(node.tag for node in p.iter()))
    blanks = len(words(line)) * 0.25 * 240 / TEXT  # of Times New Roman, 12 pt
    assert float(width) * count * 0.96 < sum(widths(bare)) < 1 - blanks  # a little smaller, for a blank of Word takes its place


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        ("\\begin{subfigure}{\\linewidth}" + "\n".join([picture("0.24\\linewidth")] * 4) + "\\caption{A}\\end{subfigure}", [0.24] * 4),
        ("\\begin{subfigure}{0.49\\linewidth}" + "\n".join([picture("0.49\\linewidth")] * 2) + "\\caption{A}\\end{subfigure}", [0.24] * 2),
        ("\\subfloat[A]{" + picture("0.4\\linewidth") + "~" + picture("0.4\\linewidth") + "}", [0.4] * 2),
    ],
    ids=["whole line", "half a line", "subfloat"],
)
@pytest.mark.parametrize("beside", [False, True])
def test_the_pictures_of_one_box_stay_beside_each_other(tmp_path: Path, box: str, expected: list[float], beside: bool) -> None:
    root, _ = finished(tmp_path, "\\begin{figure}" + box + ("\\hfill\n" if beside and expected[0] * len(expected) < 0.5 else "\\\\\n") + box + "\\caption{All}\\end{figure}")
    assert widths(root) == [pytest.approx(share, rel=0.05) for share in expected * 2]
    lines = 0
    for table in root.iter(w("tbl")):
        columns = grid(table)
        for row in table.iterfind(w("tr")):
            for width, cell in zip(columns, row.iterfind(w("tc")), strict=True):
                for line in (p for p in cell.iterfind(w("p")) if widths(p)):
                    lines += 1
                    assert sum(widths(line)) * TEXT + len(words(line)) * 0.25 * 240 <= width
    assert lines == 2


def test_columns_hold_the_pictures_and_the_words_in_them(tmp_path: Path) -> None:
    rows = ["Ours&" + "&".join([picture("0.22\\linewidth")] * 3), "&Input&\\multicolumn{2}{c}{" + picture("0.5\\linewidth") + "}"]
    for float_ in ("figure", "table"):
        root, _ = finished(tmp_path, f"\\begin{{{float_}}}\\begin{{tabular}}{{lccc}}" + "\\\\".join(rows) + f"\\end{{tabular}}\\caption{{All}}\\end{{{float_}}}")
        (table,) = root.iter(w("tbl"))
        columns = grid(table)
        assert sum(columns) <= TEXT
        assert columns[0] > 4 * 0.5 * 240  # "Ours" in one line
        assert min(columns[1:]) >= widths(root)[0] * TEXT and columns[2] + columns[3] >= widths(root)[3] * TEXT
        assert widths(root) == [0.22, 0.22, 0.22, 0.5]


def test_words_break_before_pictures_get_smaller(tmp_path: Path) -> None:
    label = "A long name of the method that needs more than one line beside its pictures"
    root, _ = finished(tmp_path, "\\begin{figure}\\begin{tabular}{lcc}" + label + "&" + "&".join([picture("0.38\\linewidth")] * 2) + "\\end{tabular}\\caption{All}\\end{figure}")
    assert widths(root) == [0.38] * 2 and sum(grid(next(root.iter(w("tbl"))))) <= TEXT


def test_a_cut_without_clip_keeps_the_shape(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\includegraphics[width=5cm,trim=72 72 72 72]{figures/result.png}", reported=("figure_option_ignored",))
    (size,) = (node for node in root.iter() if node.tag.endswith("}extent"))
    assert int(size.get("cx")) / int(size.get("cy")) == pytest.approx(2000 / 500, rel=0.01)
    assert not [node for node in root.iter() if node.tag.endswith("}srcRect")]


def test_boxes_in_a_part_leave_the_next_part_beside_it(tmp_path: Path) -> None:
    half = "\\begin{minipage}{0.48\\linewidth}" + IMG + "\\end{minipage}"
    root, _ = finished(tmp_path, "\\begin{figure}\\begin{subfigure}{0.45\\linewidth}" + half + "\\hfill\n" + half + "\\caption{A}\\end{subfigure}\\hfill\n" + part("0.45\\linewidth", "B") + "\\caption{All}\\end{figure}")
    row = next(root.iter(w("tr")))
    assert [words(cell).strip() for cell in row.iterfind(w("tc"))] == ["(a) A", "(b) B"]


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


def test_bold_in_bold_is_written_once(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\begin{tabular}{l}\\textbf{A {\\bfseries b}}\\end{tabular} \\textbf{C \\textbf{d} \\emph{e \\emph{f}}}")
    looks = [[child.tag for child in look] for look in root.iter(w("rPr"))]
    assert looks and all(len(set(look)) == len(look) for look in looks)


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


def styles_without(data: bytes, *names: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        styles = archive.read("word/styles.xml").decode()
    for name in names:
        (old,) = re.findall(rf'<w:style [^>]*w:styleId="{name}".*?</w:style>', styles, re.DOTALL)
        data = patched(data, "word/styles.xml", old, "")
    return data


def test_a_style_the_template_does_not_have_is_not_named(tmp_path: Path) -> None:
    body = "Text.\n\n\\begin{table}\\caption{T}\\begin{tabular}{ll}\\toprule A&B\\\\\\midrule 1&2\\\\\\bottomrule\\end{tabular}\\end{table}"
    root, data = finished(tmp_path, body, reference_doc=styles_without(pandoc_reference(), "Compact", "Table"))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        known = {node.get(w("styleId")) for node in ElementTree.fromstring(archive.read("word/styles.xml")).iter(w("style"))}
    named = {node.get(w("val")) for node in root.iter() if node.tag in (w("pStyle"), w("rStyle"), w("tblStyle"))}
    assert "Compact" not in known and named <= known  # LibreOffice takes a table with such paragraphs apart


def test_a_table_is_not_wider_than_the_column_of_the_template(tmp_path: Path) -> None:
    reference = patched(pandoc_reference(), "word/document.xml", "<w:sectPr>", '<w:sectPr><w:cols w:num="2" w:space="720"/>')
    with zipfile.ZipFile(io.BytesIO(reference)) as archive:
        assert b'w:num="2"' in archive.read("word/document.xml")
    plain = "\\begin{tabular}{lll}a&b&c\\end{tabular}"
    given = "\\begin{tabular}{p{0.3\\linewidth}p{0.6\\linewidth}}a&b\\end{tabular}"
    root, _ = finished(tmp_path, plain + "\n\n" + given, reference_doc=reference)
    one, two = (grid(table) for table in root.iter(w("tbl")))
    assert len(set(one)) == 1 and 0.95 * sum(two) < sum(one) + 5 and sum(one) <= (12240 - 2 * 1440 - 720) / 2 + 3
    assert 1.7 < two[1] / two[0] < 2  # each with its margins


# ---- columns with a share of the line beside columns without one

LONG = "The step of the optimiser, which is lowered by a cosine schedule until the last epoch of the training"
CELL = 216  # twips: what stands free at both sides of the text of a cell


def columns(tmp_path: Path, spec: str, rows: str, env: str = "tabular", **options: object) -> tuple[list[int], Element]:
    size = "{\\linewidth}" if env == "tabularx" else ""
    root, _ = finished(tmp_path, f"\\begin{{{env}}}{size}{{{spec}}}\\toprule {rows}\\\\\\bottomrule\\end{{{env}}}", **options)
    (table,) = root.iter(w("tbl"))
    return grid(table), table


@pytest.mark.parametrize("env", ["tabular", "longtable"])
@pytest.mark.parametrize(
    ("spec", "rows", "given", "lines"),  # the columns with a share of the line, and the longest line of those without one
    [
        ("lp{0.5\\linewidth}r", f"Parameter&Description&Value\\\\\\midrule Learning rate&{LONG}&0.001\\\\Batch size&Pictures&256", {1: 0.5}, {0: "Learning rate", 2: "0.001"}),
        ("p{0.25\\linewidth}p{0.53\\linewidth}r", f"Parameter&Levels&Count\\\\\\midrule Layer height&{LONG}&1234", {0: 0.25, 1: 0.53}, {2: "Count"}),
        ("cp{0.3\\linewidth}lr", f"A&{LONG}&Three words here&1\\\\B&b&c&2", {1: 0.3}, {0: "A", 2: "Three words here", 3: "1"}),
        ("lm{0.3\\linewidth}b{0.2\\linewidth}", f"Name&Remark&Note\\\\Ours&{LONG}&none", {1: 0.3, 2: 0.2}, {0: "Name"}),
        ("lp{0.4\\linewidth}cc", "&&\\multicolumn{2}{c}{Accuracy in per cent}\\\\A&b&71.2&90.1", {1: 0.4}, {0: "A", 2: "71.2", 3: "90.1"}),
        ("lp{0.4\\linewidth}cr", "A&b&&1\\\\C&d&&2", {1: 0.4}, {0: "A", 3: "1"}),
    ],
    ids=["l p r", "p p r", "c p l r", "m and b", "multicolumn", "empty column"],
)
def test_every_column_of_a_table_has_a_width(tmp_path: Path, env: str, spec: str, rows: str, given: dict[int, float], lines: dict[int, str]) -> None:
    found, table = columns(tmp_path, spec, rows, env)
    assert min(found) >= CELL and sum(found) <= TEXT + 2
    assert {n: found[n] for n in given} == {n: pytest.approx(share * TEXT + CELL, abs=2) for n, share in given.items()}
    for n, text in lines.items():  # in one line: letters of Times New Roman, 12 pt, are about half as wide as high
        assert found[n] >= len(text) * 0.42 * 240 + CELL, (n, text)
    assert int(table.find(w("tblPr/tblW")).get(w("w"))) == pytest.approx(sum(found), abs=len(found))
    assert table.find(w("tblPr/tblW")).get(w("type")) == "dxa"


def test_what_stands_over_several_columns_makes_them_wider_only_where_there_is_room(tmp_path: Path) -> None:
    head, _ = columns(tmp_path, "lp{0.4\\linewidth}cc", "&&\\multicolumn{2}{c}{Accuracy in per cent}\\\\A&b&1&2")
    assert head[2] + head[3] >= len("Accuracy in per cent") * 0.42 * 240 + CELL
    note, _ = columns(tmp_path, "lp{0.6\\linewidth}r", f"A&b&1\\\\\\multicolumn{{3}}{{l}}{{{LONG}, {LONG}}}")
    assert note[1] == pytest.approx(0.6 * TEXT + CELL, abs=2) and sum(note) <= TEXT + 2


def test_a_column_with_a_share_gives_way_to_one_line_of_text_but_not_to_a_paragraph(tmp_path: Path) -> None:
    label = "Learning rate of the optimiser"
    found, _ = columns(tmp_path, "lp{0.8\\linewidth}r", f"{label}&{LONG}&0.001\\\\Batch size&Pictures&256")
    assert found[0] >= len(label) * 0.42 * 240 + CELL and sum(found) == pytest.approx(TEXT, abs=3)
    assert 0.4 * TEXT < found[1] < 0.8 * TEXT
    found, _ = columns(tmp_path, "lXp{0.2\\linewidth}", f"Learning rate&{LONG} {LONG}&{LONG}", "tabularx")  # the text of X breaks
    assert found[2] == pytest.approx(0.2 * TEXT + CELL, abs=2) and sum(found) == pytest.approx(TEXT, abs=3)
    assert found[0] >= len("Learning rate") * 0.42 * 240 + CELL and found[1] > 0.4 * TEXT
    found, _ = columns(tmp_path, "p{0.9\\linewidth}p{0.9\\linewidth}l", "a&b&c")
    assert found[0] == pytest.approx(found[1], abs=2) and found[2] > CELL and sum(found) <= TEXT + 3


def test_columns_of_chinese_text(tmp_path: Path) -> None:
    text = "优化器的步长在训练过程中按余弦曲线逐渐减小一直到最后一轮训练结束为止" * 2
    found, _ = columns(tmp_path, "lp{0.8\\linewidth}r", f"训练时使用的学习率&{text}&0.001\\\\批大小&图片&256")
    assert found[0] >= 9 * 240 + CELL and 0.4 * TEXT < found[1] < 0.8 * TEXT and sum(found) == pytest.approx(TEXT, abs=3)
    found, _ = columns(tmp_path, "lXp{0.2\\linewidth}", f"学习率&{text}&{text}", "tabularx")
    assert found[0] >= 3 * 240 + CELL and found[1] > 0.5 * TEXT and found[2] == pytest.approx(0.2 * TEXT + CELL, abs=2)
    found, _ = columns(tmp_path, "p{0.47\\linewidth}p{0.47\\linewidth}l", f"{text}&{text}&训练时使用的学习率")
    assert found[2] >= 4 * 240 + CELL


@pytest.mark.parametrize("spec", ["lXr", "XX"])
def test_the_columns_of_a_tabularx_are_for_word_to_fit(tmp_path: Path, spec: str) -> None:
    found, table = columns(tmp_path, spec, "&".join(["Learning rate", LONG, "1"][: len(spec)]), "tabularx")
    assert min(found) > 0 and table.find(w("tblPr/tblLayout")) is None and table.find(w("tblPr/tblW")).get(w("type")) == "auto"


def test_pictures_in_columns_with_and_without_a_share(tmp_path: Path) -> None:
    rows = f"Ours&{LONG}&{picture('2cm')}\\\\Base&" + picture("0.5\\linewidth") + "&" + picture("3cm")
    found, table = columns(tmp_path, "lp{0.4\\linewidth}c", rows)
    cells = [[widths(cell) for cell in row.iterfind(w("tc"))] for row in table.iterfind(w("tr"))]
    assert cells[1][1] == [pytest.approx(0.2, abs=0.002)] and [cells[0][2], cells[1][2]] == [[pytest.approx(cm * 72.27 / 2.54 / 345, abs=0.002)] for cm in (2, 3)]  # shares of the text in the PDF
    assert min(found) > CELL and sum(found) <= TEXT + 2
    for row in cells:
        assert all(sum(pictures) * TEXT <= width - CELL + 2 for pictures, width in zip(row, found, strict=True))


def test_a_table_beside_a_picture_has_its_share_of_its_own_box(tmp_path: Path) -> None:
    table = f"\\begin{{tabular}}{{lp{{0.5\\linewidth}}r}}\\toprule Name&Remark&Value\\\\\\midrule Ours&{LONG}&12\\\\\\bottomrule\\end{{tabular}}"
    body = "\\begin{minipage}{0.45\\linewidth}" + IMG + "\\end{minipage}\\hfill\n\\begin{minipage}{0.5\\linewidth}" + table + "\\end{minipage}"
    root, _ = finished(tmp_path, "\\begin{figure}" + body + "\\caption{Both}\\end{figure}")
    outer, inner = (grid(table) for table in root.iter(w("tbl")))
    assert inner[1] == pytest.approx(0.25 * TEXT + CELL, abs=2) and min(inner) > CELL and sum(inner) <= 0.5 * TEXT + 2 <= outer[1]


@pytest.mark.parametrize(
    "cells",  # with the width that they take, in em: letters of 12 pt in Courier New, Times New Roman and Cambria Math, where Word sets spaces around the signs
    [
        {name: 0.6 * len(name) for name in ("--learning_rate", "tile_limit", "filter(list)", "lit.it", "MAX_ITER")},
        {"100\\%": 2.34, "\\textbf{100\\%}": 2.5, "f@1": 1.8, "R\\&D": 2.17},
        {"$n=12$": 2.98, "$p<0.05$": 3.73, "$d\\leq 10$": 2.99, "$\\omega=1$": 2.59, "$x\\to y$": 2.49, "$a+b$": 2.29, "$5\\times 5$": 2.27},
        {"$-0.12$": 2.61, "$\\pm 5\\%$": 2.19, "$<0.01$": 2.89, "$1/\\sqrt{n}$": 2.27, "$(0,1)$": 2.31, "$\\left(0.5\\right)$": 2.15, "$f=2$": 2.41},
        {"方案1": 2.75, "第1组": 3.0, "3月5日": 3.75, "模型A": 2.97, "C30混凝土": 4.92, "北京市": 3.02},  # a quarter between Chinese and Latin, and no column exactly as wide as its text
    ],
    ids=["typewriter", "signs", "relations and operators", "signs of a number, roots, brackets", "Chinese with letters and digits"],
)
def test_a_column_without_a_share_does_not_break_its_widest_cell(tmp_path: Path, cells: dict[str, float]) -> None:
    shown = [f"\\texttt{{{cell.replace('_', chr(92) + '_')}}}" if width == 0.6 * len(cell) else cell for cell, width in cells.items()]
    root, _ = finished(tmp_path, "\n\n".join(f"\\begin{{tabular}}{{lp{{0.5\\linewidth}}}}I&Meaning\\\\{cell}&{LONG}\\end{{tabular}}" for cell in shown))
    found = [(grid(table)[0] - CELL) / 240 for table in root.iter(w("tbl"))]
    assert {cell: has for (cell, needs), has in zip(cells.items(), found, strict=True) if not needs <= has <= 1.4 * needs} == {}


# ---- sub-figures in a table, and a table in a sub-figure


def beside(content: str, width: str = "0.48") -> str:
    boxes = (f"\\begin{{subfigure}}{{{share}\\linewidth}}\\centering\n{body}\n\\caption{{{title}}}\\end{{subfigure}}" for share, body, title in ((width, content, "Left"), ("0.4", IMG, "Right")))
    return "\\begin{figure}" + "\\hfill\n".join(boxes) + "\\caption{All}\\end{figure}"


@pytest.mark.parametrize("above", ["", "Input and output\n\n"])
def test_a_table_of_pictures_in_a_sub_figure_is_as_wide_as_its_pictures(tmp_path: Path, above: str) -> None:
    pictures = "\\begin{tabular}{cc}" + picture("0.45\\linewidth") + "&" + picture("0.45\\linewidth") + "\\\\ a&b\\end{tabular}"
    root, _ = finished(tmp_path, beside(above + pictures))
    outer, inner = root.iter(w("tbl"))  # and no third one around the inner one, as wide as one picture
    assert [words(cell) for cell in outer.iterfind(w("tr/tc"))] == [above.strip() + "ab(a) Left", "(b) Right"]
    assert widths(inner) == [pytest.approx(0.45 * 0.48, abs=0.002)] * 2
    assert all(0.45 * 0.48 * TEXT <= column < 0.25 * TEXT for column in grid(inner)) and sum(grid(inner)) <= grid(outer)[0]
    root, _ = finished(tmp_path, "\\begin{figure}\\begin{subfigure}{0.6\\linewidth}" + pictures + "\\caption{Only}\\end{subfigure}\\caption{All}\\end{figure}")
    (table,) = root.iter(w("tbl"))
    assert all(0.45 * 0.6 * TEXT <= column < 0.3 * TEXT for column in grid(table))


@pytest.mark.parametrize("above", ["", "Values of the run\n\n"])
def test_a_table_in_a_sub_figure_has_all_its_columns(tmp_path: Path, above: str) -> None:
    root, _ = finished(tmp_path, beside(above + f"\\begin{{tabular}}{{lp{{0.5\\linewidth}}r}}\\toprule Name&Remark&Value\\\\\\midrule Ours&{LONG}&12\\\\\\bottomrule\\end{{tabular}}", "0.55"))
    outer, inner = (grid(table) for table in root.iter(w("tbl")))
    assert inner[1] == pytest.approx(0.5 * 0.55 * TEXT + CELL, abs=2) and min(inner) >= CELL + 2 * 240 and sum(inner) <= outer[0]


def boxed(kind: str, title: str) -> str:
    shown = picture("0.4\\linewidth")
    return {
        "subfigure": f"\\begin{{subfigure}}[b]{{0.4\\linewidth}}\\centering\n{IMG}\n\\caption{{{title}}}\n\\end{{subfigure}}",
        "subfloat": f"\\subfloat[{title}]{{{shown}}}",
        "subcaptionbox": f"\\subcaptionbox{{{title}}}{{{shown}}}",
    }[kind]


@pytest.mark.parametrize("float_", ["figure", "table", "figure*"])
@pytest.mark.parametrize("end", ["\\\\", " \\\\[2mm]\n", "\n\\tabularnewline\n"])
@pytest.mark.parametrize("kind", ["subfigure", "subfloat", "subcaptionbox"])
def test_sub_figures_in_a_table_stand_in_its_rows_and_columns(tmp_path: Path, kind: str, end: str, float_: str) -> None:
    one, two, three, four = (boxed(kind, title) for title in ("One\\label{one}", "Two", "Three", "Four"))
    table = f"\\begin{{tabular}}{{cc}}\n{one} &\n{two}{end}{three} & {four}\n\\end{{tabular}}"
    root, _ = finished(tmp_path, f"\\begin{{{float_}}}\\centering\n{table}\n\\caption{{All}}\\label{{all}}\n\\end{{{float_}}}\n\nSee \\ref{{one}} and \\ref{{all}}.")
    (found,) = root.iter(w("tbl"))
    assert [[words(cell) for cell in row.iterfind(w("tc"))] for row in found.iterfind(w("tr"))] == [["(a) One", "(b) Two"], ["(c) Three", "(d) Four"]]
    assert [len(widths(cell)) for cell in found.iter(w("tc"))] == [1] * 4 and widths(root) == [pytest.approx(0.4, abs=0.002)] * 4
    assert "See 1a and 1." in [words(p) for p in root.iter(w("p"))]
    assert not [words(p) for p in root.iter(w("p")) if "&" in words(p) or words(p).strip() == "cc" or "mm" in words(p)]


def test_sub_figures_beside_names_of_rows_and_over_two_columns(tmp_path: Path) -> None:
    long = boxed("subfigure", "A title that is a good deal longer than its picture is wide, so that it breaks")
    rows = ["&Input&Output", "Ours&" + boxed("subfigure", "A") + "&" + long, "Base&\\multicolumn{2}{c}{" + boxed("subfigure", "C") + "}"]
    root, _ = finished(tmp_path, "\\begin{figure}\\begin{tabular}{lcc}" + "\\\\\n".join(rows) + "\\end{tabular}\\caption{All}\\end{figure}")
    (table,) = root.iter(w("tbl"))
    texts = [[words(cell)[:6] for cell in row.iterfind(w("tc"))] for row in table.iterfind(w("tr"))]
    assert texts == [["", "Input", "Output"], ["Ours", "(a) A", "(b) A "], ["Base", "(c) C"]]
    found = grid(table)
    assert found[1] == pytest.approx(found[2], abs=2)  # the title breaks where its box ends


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


@pytest.mark.parametrize("limits", ["", "\\limits"])
def test_a_brace_in_a_mathop_keeps_what_it_spans(tmp_path: Path, limits: str) -> None:
    root, _ = finished(tmp_path, "\\[ x = \\mathop{\\underbrace{a+b}}" + limits + "_{c} + d \\]")
    assert words(next(root.iter(m("groupChr")))) == "a+b" and "x=a+bc+d" in re.sub(r"\s", "", words(root))


def test_a_limit_below_a_word_is_no_brace(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\[ \\min_{x} f(x) \\]")
    assert not list(root.iter(m("groupChr"))) and len(list(root.iter(m("limLow")))) == 1


def test_an_item_with_a_label_of_its_own_has_no_bullet(tmp_path: Path) -> None:
    root, _ = finished(tmp_path, "\\begin{enumerate}[label=(\\roman*)]\\item[(A)] One.\\item[(B)] Two.\\end{enumerate}\\begin{itemize}\\item Three.\\end{itemize}")
    lists = {words(p): p.find(w("pPr/numPr/numId")).get(w("val")) for p in root.iter(w("p")) if p.find(w("pPr/numPr")) is not None}
    assert {text: number == "1000" for text, number in lists.items()} == {"(A) One.": True, "(B) Two.": True, "Three.": False}
    root, _ = finished(tmp_path, "\\begin{itemize}\\item[] One.\\item[--] Two.\\item Three.\\end{itemize}")
    lists = {words(p): p.find(w("pPr/numPr/numId")).get(w("val")) for p in root.iter(w("p")) if p.find(w("pPr/numPr")) is not None}
    assert {text: number == "1000" for text, number in lists.items()} == {"One.": True, "Two.": False, "Three.": False}  # a dash is the bullet of Word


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
