from __future__ import annotations

import re
import struct
import zlib

import pytest
from orange_core.papers.wordlook import natural_size, picture_places, read_length

MAIN = "\\documentclass{article}\n"  # its text is 345 pt wide
TWO = "\\documentclass[twocolumn]{article}\\usepackage[textwidth=490pt,columnsep=10pt]{geometry}"
IMG = "\\includegraphics[width=\\linewidth]{a.png}"


def png(width: int, height: int, per_metre: int = 0) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    density = chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1)) if per_metre else b""
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) + density + chunk(b"IDAT", b"") + chunk(b"IEND", b"")


def places(text: str, main: str = MAIN) -> list:
    return list(picture_places(text, main, {"a.png": png(200, 100), "wide.png": png(4000, 1000)}).values())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.45\\linewidth", 90),
        (".5 \\linewidth", 100),
        ("\\linewidth", 200),
        ("1in", 72.27),
        ("72", 72.27),  # graphicx counts in bp
        ("\\dimexpr\\linewidth-2cm\\relax", 200 - 2 * 72.27 / 2.54),
        ("(\\linewidth - 6pt) * \\real{0.5}", 97),
        ("\\dimexpr(\\linewidth-2\\tabcolsep)/2\\relax", 94),
        ("-.5\\linewidth", -100),
        ("\\unknown", None),
        ("0.5\\linewidth\\linewidth", None),
        ("2cm+3", None),
        ("1/0", None),
        ("", None),
    ],
)
def test_lengths(text: str, expected: float | None) -> None:
    known = {"linewidth": 200.0, "tabcolsep": 6.0, "em": 10.0}
    assert read_length(text, known) == (None if expected is None else pytest.approx(expected))


def test_deep_or_long_lengths_are_no_trouble() -> None:
    assert read_length("(" * 5000 + "1pt" + ")" * 5000, {}) is None
    assert read_length("+".join(["1pt"] * 5000), {}) == pytest.approx(5000)


@pytest.mark.parametrize(
    ("body", "widths"),
    [
        ("\\includegraphics[width=0.5\\textwidth]{a.png}", [0.5]),
        ("\\includegraphics[width=69pt]{a.png}", [0.2]),
        ("\\includegraphics{a.png}", [200 * 72.27 / 72 / 345]),  # 200 pixels at 72 dots to an inch
        ("\\includegraphics[scale=0.5]{a.png}", [100 * 72.27 / 72 / 345]),
        ("\\includegraphics[height=69pt]{a.png}", [0.4]),
        ("\\includegraphics[width=\\linewidth,height=69pt,keepaspectratio]{a.png}", [0.4]),
        ("\\includegraphics[width=2\\linewidth]{a.png}", [1]),  # as wide as the text at most
        ("\\includegraphics{wide.png}", [1]),
        ("\\includegraphics[max width=0.6\\linewidth]{wide.png}", [0.6]),
        ("\\begin{minipage}{0.4\\textwidth}" + IMG + "\\includegraphics[width=0.5\\textwidth]{a.png}\\end{minipage}", [0.4, 0.2]),
        ("\\begin{subfigure}[b]{0.4\\textwidth}\\includegraphics[width=0.5\\columnwidth]{a.png}\\end{subfigure}", [0.2]),
        ("\\begin{minipage}{0.8\\linewidth}\\begin{subfigure}{0.5\\linewidth}" + IMG + "\\end{subfigure}" + IMG + "\\end{minipage}" + IMG, [0.4, 0.8, 1]),
        ("\\parbox{0.4\\textwidth}{" + IMG + "\\includegraphics[width=0.5\\textwidth]{a.png}}", [0.4, 0.5]),  # only \linewidth is that of the box
        ("\\subfloat[A]{\\includegraphics[width=0.45\\linewidth]{a.png}}", [0.45]),
        ("\\subcaptionbox{A}[0.4\\linewidth]{" + IMG + "}", [0.4]),
        *((f"\\subcaptionbox{{A}}[0.4\\{line}]{{\\includegraphics[width=0.4\\{line}]{{a.png}}}}", [0.4]) for line in ("textwidth", "columnwidth")),  # a \\parbox
        ("\\begin{wrapfigure}{r}{0.4\\textwidth}" + IMG + "\\end{wrapfigure}", [0.4]),
        ("\\begin{tabular}{p{0.3\\linewidth}c}" + IMG + "&\\includegraphics[width=0.2\\linewidth]{a.png}\\end{tabular}", [0.3, 0.2]),
        ("\\begin{tabularx}{\\linewidth}{@{}XX@{}}" + IMG + "&" + IMG + "\\end{tabularx}", [0.5 - 12 / 345] * 2),
        ("\\begin{multicols}{2}" + IMG + "\\end{multicols}", [0.5 - 5 / 345]),
        ("\\begin{itemize}\\item " + IMG + "\\end{itemize}", [1 - 25 / 345]),
        ("\\begin{adjustwidth}{34.5pt}{69pt}" + IMG + "\\end{adjustwidth}", [0.7]),
        ("\\resizebox{0.5\\linewidth}{!}{\\includegraphics[width=10cm]{a.png}}", [0.5]),
        ("\\resizebox{\\linewidth}{!}{\\includegraphics[width=2cm]{a.png}\\includegraphics[width=6cm]{a.png}}", [0.25, 0.75]),
        ("\\scalebox{0.5}{" + IMG + "}", [0.5]),
        ("\\newlength{\\w}\\setlength{\\w}{0.3\\linewidth}\\includegraphics[width=\\w]{a.png}", [0.3]),
        ("{\\setlength{\\linewidth}{3cm}" + IMG + "}" + IMG, [72.27 * 3 / 2.54 / 345, 1]),
        ("\\includegraphics[width=5truecm]{a.png}", [5 * 72.27 / 2.54 / 345]),
        ("\\includegraphics[width=\\nobodyknows]{a.png}", [200 * 72.27 / 72 / 345]),  # that of its file
    ],
)
def test_the_width_latex_prints(body: str, widths: list[float | None]) -> None:
    assert [place.width for place in places(body)] == [None if width is None else pytest.approx(width, abs=0.01) for width in widths]


def test_widths_in_a_paper_of_two_columns() -> None:
    body = "\\begin{figure}" + IMG + "\\includegraphics[width=0.25\\textwidth]{a.png}\\end{figure}\\begin{figure*}" + IMG + "\\includegraphics[width=\\columnwidth]{a.png}\\end{figure*}"
    assert [place.width for place in places(body, TWO)] == [pytest.approx(x, abs=0.01) for x in (1, 0.25 * 490 / 240, 1, 240 / 490)]


ONE_ELEVEN = "\\documentclass[11pt]{article}"
CM = 72.27 / 2.54


@pytest.mark.parametrize(
    ("main", "text", "column"),  # what pdflatex prints as \\textwidth and \\columnwidth
    [
        (MAIN + "\\setlength{\\textwidth}{16cm}", 455.2, 455.2),
        (ONE_ELEVEN + "\\setlength\\textwidth{6.5in}", 469.8, 469.8),
        (ONE_ELEVEN + "\\addtolength{\\textwidth}{3cm}", 445.4, 445.4),
        ("\\documentclass[twocolumn]{article}\\setlength{\\textwidth}{18cm}\\setlength{\\columnsep}{8mm}", 512.1, 244.7),
        ("\\documentclass[twocolumn]{article}\\usepackage[margin=2cm]{geometry}\\setlength{\\columnsep}{1cm}", 500.5, 236.0),
        ("\\documentclass[journal]{IEEEtran}\\addtolength{\\columnsep}{8pt}", 516.0, 248.0),
        ("\\documentclass[twocolumn]{article}\\setlength{\\columnsep}{9mm}\\usepackage[a4paper,margin=2cm]{geometry}", 483.7, 229.0),
        ("\\documentclass[twocolumn]{article}\\setlength{\\columnsep}{9mm}\\usepackage[a4paper,margin=2cm,columnsep=5mm]{geometry}", 483.7, 234.7),  # geometry sets it again
        ("\\documentclass[twocolumn]{article}\\usepackage[a4paper,margin=2cm,columnsep=5mm]{geometry}\\setlength{\\columnsep}{9mm}", 483.7, 229.0),
        ("\\documentclass[twocolumn]{article}\\usepackage[a4paper,margin=2cm,columnsep=5mm]{geometry}\\setlength{\\columnsep}{9mm}\\geometry{left=3cm}", 455.2, 220.5),
        (ONE_ELEVEN + "\\usepackage[a4paper,margin=2.5cm]{geometry}\\setlength{\\textwidth}{14cm}", 398.3, 398.3),
        (ONE_ELEVEN + "\\setlength{\\textwidth}{12cm}\\usepackage[a4paper,margin=2.5cm]{geometry}", 455.2, 455.2),  # geometry sets the page again
        (ONE_ELEVEN + "\\setlength{\\textwidth}{12cm}\\usepackage{geometry}\\geometry{a4paper,margin=2.5cm}", 455.2, 455.2),
    ],
)
def test_a_main_file_that_sets_the_width_of_the_text(main: str, text: float, column: float) -> None:
    half = "\\begin{subfigure}{0.48\\linewidth}\\includegraphics[width=\\textwidth]{a.png}\\caption{x}\\end{subfigure}"
    found = places(f"\\includegraphics[width=0.5\\linewidth]{{a.png}}\\includegraphics[width=0.3\\textwidth]{{a.png}}\\includegraphics[width=5cm]{{a.png}}{IMG}\\begin{{figure}}{half}\\hfill\n{half}\\end{{figure}}", main)
    assert [place.width for place in found] == [pytest.approx(width, abs=0.004) for width in (0.5, 0.3 * text / column, 5 * CM / column, 1, 0.48, 0.48)]
    assert [(place.row, place.cell) for place in found[4:]] == [(1, 0), (1, 1)]


@pytest.mark.parametrize("name", ["textwidth", "columnsep", "tabcolsep", "textheight"])
def test_a_length_of_the_page_nobody_can_read_stays_as_it_was(name: str) -> None:
    table = "\\resizebox{0.5\\linewidth}{!}{\\begin{tabular}{c}" + IMG + "\\end{tabular}}"
    for main, text in ((TWO + f"\\setlength{{\\{name}}}{{\\unknown}}", ""), (TWO, f"\\setlength{{\\{name}}}{{\\unknown}}")):
        body = text + IMG + table + "\\begin{multicols}{2}" + IMG + "\\end{multicols}"
        assert [place.width for place in places(body, main)] == [place.width for place in places(body.removeprefix(text), TWO)]


@pytest.mark.parametrize("main", [MAIN, TWO])
@pytest.mark.parametrize("name", ["sidewaysfigure", "sidewaysfigure*", "sidewaystable"])
def test_in_a_rotated_float_every_width_is_the_height_of_the_page(name: str, main: str) -> None:
    half = "\\begin{subfigure}{0.48\\textwidth}\\includegraphics[width=\\textwidth]{a.png}\\end{subfigure}"
    body = f"\\begin{{{name}}}\\includegraphics[width=0.9\\textwidth]{{a.png}}\\includegraphics[width=0.8\\columnwidth]{{a.png}}{half}\\end{{{name}}}{IMG}"
    assert [place.width for place in places(body, main)] == [pytest.approx(x, abs=0.001) for x in (0.9, 0.8, 0.48, 1)]


@pytest.mark.parametrize(
    ("main", "height", "column"),  # what LaTeX prints as \\textheight and \\columnwidth
    [
        ("\\documentclass[journal]{IEEEtran}", 696, 252),
        ("\\documentclass[10pt,conference]{IEEEtran}", 672, 252),
        ("\\documentclass[final,5p,times,twocolumn]{elsarticle}", 682, 252),
        ("\\documentclass[3p]{elsarticle}", 622, 468),
        ("\\documentclass[preprint,12pt]{elsarticle}", 548.5, 390),
        ("\\documentclass[sigconf]{acmart}", 626, 241),
        ("\\documentclass[aps,prl,twocolumn]{revtex4-2}", 672, 246),
        ("\\documentclass{llncs}", 549, 347),
        ("\\documentclass[letterpaper]{article}\\usepackage[submission]{aaai2026}", 650, 239),
    ],
)
def test_a_share_of_the_height_of_the_page(main: str, height: float, column: float) -> None:
    (place,) = places("\\includegraphics[height=0.1\\textheight]{a.png}", main)
    assert place.width == pytest.approx(0.2 * height / column, rel=0.02)


@pytest.mark.parametrize(
    ("table", "width"),  # what pdflatex prints
    [
        ("{lcc}A long name of the method&Value&Picture\\\\Ours&0.5&\\includegraphics[width=5cm]{a.png}", 0.440),
        ("{p{4cm}c}&\\multicolumn{1}{c}{Out}\\\\\\cmidrule(lr){2-2}Words that fill more than one line of this column&\\includegraphics[width=5cm]{a.png}", 0.508),
        ("{cc}\\toprule\\multicolumn{2}{c}{\\includegraphics[width=10cm]{a.png}}\\\\A&B", 0.960),
    ],
)
def test_a_table_made_to_fit_is_as_wide_as_its_widest_cells(table: str, width: float) -> None:
    (place,) = places("\\resizebox{\\linewidth}{!}{\\begin{tabular}" + table + "\\end{tabular}}")
    assert place.width == pytest.approx(width, rel=0.04)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("\\makecell{Ground truth\\\\of the test set}", "\\makecell{Ours with\\\\attention}"),
        ("\\makecell{\\includegraphics[width=3cm]{a.png}\\\\[2pt]\\includegraphics[width=3cm]{a.png}}", "\\shortstack{PSNR 31\\\\SSIM 0.9}"),
        ("{\\centering First line\\\\[2pt]Second line\\par}", "First line\\newline Second line"),
    ],
)
def test_lines_in_a_cell_do_not_make_a_table_wider(before: str, after: str) -> None:
    table = "Input&" + before + "&" + after + "\\tabularnewline " + "&".join(["\\includegraphics[width=3cm]{a.png}"] * 3)
    lines_end = re.sub(r"\\\\(\[2pt\])?", lambda _: "\\newline ", table)  # as the pass before has written it
    for body in (table, lines_end):
        found = places("\\resizebox{\\linewidth}{!}{\\begin{tabular}{ccc}" + body + "\\end{tabular}}")
        picture = 3 * 72.27 / 2.54
        assert all(place.width == pytest.approx(picture / (3 * picture + 36)) for place in found)


def test_parts_as_wide_as_stacked_pictures_stay_side_by_side() -> None:
    stacked = "\\subfloat[A]{\\begin{tabular}{@{}c@{}}{\\includegraphics[width=0.28\\linewidth]{a.png}\\newline \\includegraphics[width=0.28\\linewidth]{a.png}}\\end{tabular}}"
    found = places("\\begin{figure}" + "\n".join([stacked] * 3) + "\\end{figure}")
    assert [(place.row, place.cell) for place in found] == [(1, 0), (1, 0), (1, 1), (1, 1), (1, 2), (1, 2)]


PARTS = "\\begin{figure}" + "\\hfill ".join(["\\begin{subfigure}{%s}" + IMG + "\\end{subfigure}"] * 2) + "\\end{figure}"


@pytest.mark.parametrize(
    ("main", "files", "given", "width"),
    [
        ("\\newcommand{\\halfcol}{0.48\\columnwidth}", [], "\\halfcol", 0.48),
        ("", ["\\newcommand*\\halfcol{0.48\\columnwidth}"], "\\halfcol", 0.48),
        ("", ["\\def\\half@col{0.48}\\def\\halfcol{\\half@col\\columnwidth}"], "\\halfcol", 0.48),
        ("", ["\\newcommand{\\duo}{0.48}"], "\\duo\\columnwidth", 0.48),
        ("", ["\\newlength{\\pw}\\setlength{\\pw}{0.48\\columnwidth}"], "\\pw", 0.48),  # \\columnwidth is that of one column there, too
        ("\\newlength{\\pw}\\setlength{\\pw}{0.48\\columnwidth}", [], "\\pw", 0.48),
        ("\\renewcommand{\\halfcol}{0.4\\columnwidth}", ["\\newcommand{\\halfcol}{0.48\\columnwidth}"], "\\halfcol", 0.4),
        ("\\providecommand{\\halfcol}{0.4\\columnwidth}", ["\\newcommand{\\halfcol}{0.48\\columnwidth}"], "\\halfcol", 0.48),
    ],
)
def test_widths_the_template_names(main: str, files: list[str], given: str, width: float) -> None:
    found = list(picture_places(PARTS.replace("%s", given), TWO + main, {"a.png": png(200, 100)}, files).values())
    assert [(place.width, place.cell, place.around) for place in found] == [(pytest.approx(width), 0, ()), (pytest.approx(width), 1, ())]


@pytest.mark.parametrize(
    ("body", "files", "width"),
    [
        ("\\includegraphics[width=\\pw]{a.png}", ["\\newcommand{\\pw}{0.4\\linewidth}"], 0.4),
        ("\\includegraphics[scale=\\s]{a.png}", ["\\newcommand{\\s}{0.5}"], 100 * 72.27 / 72 / 345),
        ("\\scalebox{\\s}{\\includegraphics[width=\\linewidth]{a.png}}", ["\\newcommand{\\s}{0.5}"], 0.5),
        ("\\resizebox{\\pw}{!}{\\includegraphics[width=10cm]{a.png}}", ["\\newcommand{\\pw}{0.4\\linewidth}"], 0.4),
        ("\\begin{tabular}{p{\\pw}l}" + IMG + "&x\\end{tabular}", ["\\newcommand{\\pw}{0.3\\linewidth}"], 0.3),
        ("\\begin{tabular}{l*{2}{P{0.3\\linewidth}}}x&" + IMG + "&y\\end{tabular}", ["\\newcolumntype{P}[1]{>{\\centering}p{#1}}"], 0.3),
        ("\\begin{tabularx}{\\linewidth}{@{}YY@{}}" + IMG + "&x\\end{tabularx}", ["\\newcolumntype{Y}{>{\\centering}X}"], 0.5 - 12 / 345),
        # a cell over several columns has a width of its own, or that of the line, and not that of the first column
        ("\\begin{tabular}{*{3}{p{0.3\\linewidth}}}x&y&z\\\\\\midrule[1pt]\\multicolumn{3}{c}{\\includegraphics[width=0.8\\linewidth]{a.png}}\\end{tabular}", [], 0.8),
        ("\\begin{tabular}{*{3}{p{0.3\\linewidth}}}\\rowcolor{gray}\\multicolumn{2}{p{0.6\\linewidth}}{" + IMG + "}&z\\end{tabular}", [], 0.6),
        ("\\begin{tabular}{*{3}{p{0.3\\linewidth}}}\\multicolumn{2}{P}{" + IMG + "}&z\\end{tabular}", ["\\newcolumntype{P}{>{\\centering}p{0.6\\linewidth}}"], 0.6),
        ("\\begin{tabularx}{\\linewidth}{XX}\\multicolumn{2}{c}{\\includegraphics[width=0.8\\linewidth]{a.png}}\\\\x&y\\end{tabularx}", [], 0.8),
        ("\\begin{tabularx}{\\linewidth}{XX}\\multicolumn{1}{X|}{" + IMG + "}&x\\end{tabularx}", [], 0.5 - 12 / 345),
        ("\\begin{tabularx}{\\linewidth}{YY}\\multicolumn{1}{|Y|}{" + IMG + "}&x\\end{tabularx}", ["\\newcolumntype{Y}{>{\\centering}X}"], 0.5 - 12 / 345),
        ("\\begin{tabular}{cc}\\multicolumn{2}{X}{" + IMG + "}\\end{tabular}", [], 1.0),  # no X to be as wide as
    ],
)
def test_macros_and_columns_of_the_template_around_a_picture(body: str, files: list[str], width: float) -> None:
    (place,) = picture_places(body, MAIN, {"a.png": png(200, 100)}, files).values()
    assert (place.width, place.unread, place.around) == (pytest.approx(width), (), ())


@pytest.mark.parametrize(
    ("body", "files", "written"),
    [
        ("\\begin{subfigure}{\\halfcol}" + IMG + "\\end{subfigure}", [], "\\halfcol"),
        ("\\begin{subfigure}{\\halfcol}" + IMG + "\\end{subfigure}", ["\\newcommand{\\halfcol}{5cm}", "\\newcommand{\\halfcol}{6cm}"], "\\halfcol"),  # which one holds?
        ("\\begin{minipage}{\\col{2}}" + IMG + "\\end{minipage}", ["\\newcommand{\\col}[1]{\\dimexpr\\linewidth/#1}"], "\\col{2}"),
        ("\\resizebox{\\w}{!}{" + IMG + "}", [], "\\w"),
        ("\\scalebox{\\s}{" + IMG + "}", [], "\\s"),
        ("\\begin{tabular}{p{\\w}}" + IMG + "\\end{tabular}", [], "\\w"),
        ("\\begin{tabularx}{\\w}{X}" + IMG + "\\end{tabularx}", [], "\\w"),
        ("\\begin{wrapfigure}{r}{\\w}" + IMG + "\\end{wrapfigure}", [], "\\w"),
    ],
)
def test_a_width_around_a_picture_that_cannot_be_read_is_told(body: str, files: list[str], written: str) -> None:
    (place,) = picture_places(body, MAIN, {"a.png": png(200, 100)}, files).values()
    assert place.around == (written,)
    assert not picture_places(body.replace(IMG, "") + IMG, MAIN, {"a.png": png(200, 100)}, files).popitem()[1].around


def test_what_cannot_be_read_is_told_and_a_cut_is_noted() -> None:
    cut, unclipped, unknown, missing = places(
        "\\includegraphics[trim=50 0 50 25,clip,width=69pt]{a.png}\\includegraphics[trim=50 0 50 0]{a.png}"
        "\\includegraphics[width=\\w]{a.png}\\includegraphics[trim=1 1 1 1,clip]{b.png}"
    )
    assert cut.crop == pytest.approx((0.25, 0.25, 0.25, 0)) and cut.width == pytest.approx(0.2) and cut.height == pytest.approx(0.15)
    assert (cut.unread, unclipped.unread, unknown.unread, missing.unread) == ((), ("trim",), ("width",), ("trim",))


@pytest.mark.parametrize("clip", ["", ",clip=false"])
def test_a_cut_that_is_not_made_does_not_change_the_shape(clip: str) -> None:
    (place,) = places(f"\\includegraphics[width=69pt,trim=50 0 50 25{clip}]{{a.png}}")
    assert place.crop is None and place.width == pytest.approx(0.2) and place.height in (None, pytest.approx(0.1))


def test_a_picture_as_high_as_a_letter_keeps_its_size() -> None:
    letter, line = places("\\includegraphics[height=1em]{a.png}\\includegraphics[height=\\baselineskip]{a.png}")
    assert letter.width is None and letter.points == pytest.approx((20 * 72 / 72.27, 10 * 72 / 72.27))
    assert line.width is None and line.points == pytest.approx((24 * 72 / 72.27, 12 * 72 / 72.27)) and line.unread == ()


def rows(body: str) -> list[tuple[int, int]]:
    return [(place.row, place.cell) for place in places(body)]


def part(width: str, more: str = "") -> str:
    return "\\begin{subfigure}{" + width + "}" + IMG + "\\caption{x}\\end{subfigure}" + more


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (part("0.4\\linewidth", "\\hfill\n") + part("0.4\\linewidth"), [(1, 0), (1, 1)]),
        (part("0.4\\linewidth", "\n\n") + part("0.4\\linewidth"), [(1, 0), (2, 0)]),
        (part("0.4\\linewidth", "\\\\") + part("0.4\\linewidth"), [(1, 0), (2, 0)]),
        (part("0.4\\linewidth", " ") * 4, [(1, 0), (1, 1), (2, 0), (2, 1)]),  # two fill a line
        (part("0.6\\linewidth") * 2, [(1, 0), (1, 1)]),  # nothing between them: no place to break the line
        ("\\begin{minipage}{\\linewidth}" + part("0.4\\linewidth", " ") * 2 + "\\end{minipage}", [(1, 0), (1, 1)]),
        (IMG + "\n\n" + IMG, [(0, 0), (0, 0)]),  # no boxes
    ],
)
def test_parts_that_stand_in_one_line(body: str, expected: list[tuple[int, int]]) -> None:
    assert rows("\\begin{figure}" + body + "\\end{figure}") == expected


# between boxes that fill the line to the last point: whether TeX keeps them in one
ONE_LINE = ["", "\\hfill\n", "\\hfill ", "\\hfil\n", "\\hss\n", "~", "\\hspace*{1em}", "\\,", "\\enspace\n"]
TWO_LINES = ["\n", " ", "\\ ", "\\space\n", "\\hspace{1em}", "\\hskip 1em plus 1fil ", "\\quad\n", "\\hfill\\ "]


@pytest.mark.parametrize(("space", "last"), [*((space, 1) for space in ONE_LINE), *((space, 2) for space in TWO_LINES)])
def test_boxes_and_pictures_that_fill_the_line(space: str, last: int) -> None:
    assert rows("\\begin{figure}" + space.join([part(".25\\linewidth")] * 4) + "\\end{figure}") == [(1, 0), (1, 1), (1, 2), (1, 3) if last == 1 else (2, 0)]
    bare = places("\\begin{figure}" + space.join(["\\includegraphics[width=.25\\linewidth]{a.png}"] * 4) + "\\end{figure}")
    assert [(place.row, place.line) for place in bare] == [(0, 1)] * 3 + [(0, 1 if last == 1 else 0)]


@pytest.mark.parametrize(("width", "space", "last"), [(0.33, "\\hfill\n", 1), (0.33, "\n", 2), (0.325, "\n", 1), (0.33, "\\quad\n", 2), (0.3, "\\quad\n", 1)])
def test_three_boxes_that_almost_fill_the_line(width: float, space: str, last: int) -> None:
    assert [row for row, _ in rows("\\begin{figure}" + space.join([part(f"{width}\\linewidth")] * 3) + "\\end{figure}")] == [1, 1, last]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("%s %s\n\n%s %s", [1, 1, 2, 2]),
        ("%s\\\\%s", [0, 0]),
        ("%s and %s", [0, 0]),
        ("\\begin{tabular}{cc}%s %s&%s\\end{tabular}", [1, 1, 0]),
        ("\\begin{minipage}{\\linewidth}%s\\end{minipage}%s", [0, 0]),
        ("\\subfloat[A]{%s %s %s}", [1, 1, 1]),  # as wide as what is in it: no line ends in it
    ],
)
def test_pictures_that_share_a_line(body: str, expected: list[int]) -> None:
    pictures = ["\\includegraphics[width=0.48\\linewidth]{a.png}"] * body.count("%s")
    assert [place.line for place in places(body % tuple(pictures))] == expected


def test_boxes_in_a_part_are_no_rows_of_the_figure() -> None:
    half = "\\begin{minipage}{0.48\\linewidth}" + IMG + "\\end{minipage}"
    both = "\\begin{subfigure}{0.45\\linewidth}" + half + "\\hfill\n" + half + "\\caption{x}\\end{subfigure}"
    assert rows("\\begin{figure}" + both + "\\hfill\n" + part("0.45\\linewidth") + "\\end{figure}") == [(1, 0), (1, 0), (1, 1)]


def test_text_beside_a_picture_has_a_cell() -> None:
    (place,) = places("\\begin{figure}\\begin{minipage}{0.6\\linewidth}" + IMG + "\\end{minipage}\\hfill\\begin{minipage}{0.3\\linewidth}Words.\\end{minipage}\\end{figure}")
    assert [(round(cell.width, 2), cell.picture) for cell in place.cells] == [(0.6, True), (0.3, False)]


def test_parts_outside_a_float_and_in_a_box_with_a_title_of_its_own() -> None:
    both = "\\begin{minipage}{0.48\\linewidth}" + part("0.4\\linewidth", " ") * 2 + "\\captionof{figure}{A}\\end{minipage}"
    assert [place.cell for place in places(both + "\\hfill " + both)] == [0, 1, 0, 1]
    assert [place.cell for place in places("Text.\n\n" + both)] == [0, 1]


def test_the_size_of_a_file() -> None:
    assert natural_size(png(300, 150)) == (300, 150)
    assert natural_size(png(300, 150, per_metre=11811)) == pytest.approx((72, 36), rel=1e-3)
    assert natural_size(b"\xff\xd8\xff\xe0\x00\x10JFIF\0\x01\x01\x01\x00\x90\x00\x90\x00\x00\xff\xc0\x00\x0b\x08\x00\x64\x00\xc8\x01\x01\x11\x00") == (100, 50)
    assert natural_size(b"%PDF-broken") is None and natural_size(b"\x89PNG\r\n\x1a\n") is None and natural_size(b"GIF89a") is None
