"""The sample paper of an official template → Orange's marker text (docs/dev/WRITING.md §5a). Pure: small samples
of our own in the manner of the classes; no file of a publisher, no TeX."""

from __future__ import annotations

import re
import time

import pytest
from orange_core.papers.sanitize import sanitize_template_files
from orange_core.papers.templatemap import (
    Mapped,
    class_values,
    convert,
    in_use,
    read_sample,
    sample_lines,
    switches,
    view,
    without_authors,
)

ONE = "\\section{Introduction}\nText.\n\\bibliographystyle{plain}\n\\bibliography{refs}\n"


def sample(front: str, *, preamble: str = "", options: str = "", cls: str = "conf", rest: str = ONE) -> str:
    return f"\\documentclass{options}{{{cls}}}\n{preamble}\n\\begin{{document}}\n{front}\n{rest}\\end{{document}}\n"


def mapped(
    text: str, files: dict[str, str] | None = None, styles: dict[str, str] | None = None, bst: list[str] | None = None, tex_live: dict[str, str] | None = None
) -> Mapped:
    files = files or {}
    return convert(text, lambda name: files.get(name) or files.get(name + ".tex"), styles or {}, bst or [], (tex_live or {}).get)


def notes(m: Mapped) -> dict[str, list[str]]:
    return {n["code"]: n["items"] for n in m.notes}


def body(m: Mapped) -> str:
    """The document part without the lines every template gets."""
    text = m.main.partition("\\begin{document}")[2]
    return text.partition("@@ORANGE_BODY@@")[0].strip()


AUTHORS = {
    "article": "\\author{Janet Roebling \\\\ Some Place \\and John Doe \\\\ Other Place}",
    "names": "\\author{Janet Roebling$^1$, John Doe$^2$ \\\\ $^1$Some Place, $^2$Other Place}",
    "ieee": "\\author{\\IEEEauthorblockN{Janet Roebling}\\IEEEauthorblockA{Some Place}\\and\\IEEEauthorblockN{John Doe}}",
    "elsarticle": "\\author[1]{Janet Roebling\\corref{cor}}\n\\ead{jane@some.place}\n\\affiliation[1]{organization={Some Place}}\n\\cortext[cor]{Main author}",
    "acm": "\\author{Janet Roebling}\n\\affiliation{\\institution{Some Place}\\country{Utopia}}\n\\email{jane@some.place}",
    "llncs": "\\author{Janet Roebling\\inst{1} \\and John Doe\\inst{2}}\n\\institute{Some Place \\and Other Place}",
    "cas": "\\author[1]{Janet Roebling}[orcid=0]\n\\cormark[1]\n\\ead{jane@some.place}\n\\affiliation[1]{organization={Some Place}}\n\\cortext[1]{Main author}",
    "icml": "\\begin{icmlauthorlist}\n\\icmlauthor{Janet Roebling}{yyy}\n\\end{icmlauthorlist}\n\\icmlaffiliation{yyy}{Some Place}\n"
    "\\icmlcorrespondingauthor{Janet Roebling}{jane@some.place}",
    "aaai": "\\author{Janet Roebling\\textsuperscript{\\rm 1}}\n\\affiliations{\\textsuperscript{\\rm 1}Some Place}",
}


@pytest.mark.parametrize("style", AUTHORS)
def test_the_author_block_of_the_sample_says_how_the_class_writes_authors(style: str) -> None:
    m = mapped(sample(f"\\title{{A Made Up Study}}\n{AUTHORS[style]}\n\\maketitle\n\\begin{{abstract}}Words.\\end{{abstract}}"))
    assert m.front.authors == style
    marker = "\\author{@@ORANGE_AUTHORS@@}" if style == "article" else "@@ORANGE_AUTHORS@@"
    running = "@@ORANGE_RUNNING@@\n" if style == "cas" else ""  # without a short title the class prints words of its own
    assert body(m) == f"\\title{{@@ORANGE_TITLE@@}}\n{running}{marker}\n\\maketitle\n@@ORANGE_ABSTRACT@@"
    for word in ("Jane", "John", "Some Place", "Made Up", "Words", "Utopia"):
        assert word not in m.main
    assert "authors_not_mapped" not in notes(m)
    assert any("Janet Roebling" in piece for piece in m.sample_text)


@pytest.mark.parametrize(
    "block",
    ["\\author{Janet Roebling}\\affil{Some Place}", "\\institute{Some Place}"],
)
def test_authors_of_an_unknown_kind_are_not_guessed(block: str) -> None:
    m = mapped(sample(f"\\title{{A}}\n{block}\n\\maketitle"))
    assert m.front.authors == "none" and "authors_not_mapped" in notes(m)
    assert "Jane" not in m.main and "Some Place" not in m.main


@pytest.mark.parametrize(
    ("between", "style"), [("\\and", "article"), ("\\And", "rows"), ("\\AND", "rows"), ("\\AND John Smith \\And", "rows"), (",", "names")]
)
def test_what_stands_between_two_authors_says_how_the_class_sets_them(between: str, style: str) -> None:
    m = mapped(sample(f"\\title{{A}}\n\\author{{Janet Roebling {between} John Doe}}\n\\maketitle"))
    assert m.front.authors == style


def test_words_that_the_class_prints_itself_are_not_made_up() -> None:
    notice = "\\def\\notice{Copyright, Association for  the\n Advancement of Things.}\n% Janet Roebling\n"
    text = sample("\\title{A Made Up Study}\n\\author{Association for the Advancement of Things \\\\ Janet Roebling}\n\\maketitle")
    assert mapped(text, styles={"conf": notice}).sample_text == ["A Made Up Study", "Janet Roebling"]
    assert mapped(text, tex_live={"conf.cls": notice}).sample_text == ["A Made Up Study", "Janet Roebling"]
    assert len(mapped(text, styles={"conf": ""}).sample_text) == 3


def test_lines_of_the_sample_that_the_pdf_shows_are_named() -> None:
    main = "\\documentclass{conf}\n\\fancyhead[L]{Smith and Jones}\n% \\corres{Smith and Jones}\n\\secondnote{Never printed here}\n\\begin{document}\n"
    found = sample_lines({"main.tex": main, "parts/a.tex": "\n\\def\\x{Smith and Jones}"}, lambda piece: "Smith and Jones" in piece)
    assert found == ["2: \\fancyhead[L]{Smith and Jones}", "parts/a.tex:2: \\def\\x{Smith and Jones}"]


@pytest.mark.parametrize(
    ("unit", "end"),
    [
        ("\\usepackage[", ""), ("\\x{", ""), ("\\title{", ""), ("\\begin{", ""), ("\\url{", ""), ("\\href[", ""), ("\\newtheorem[", ""), ("\\iffalse a\\fi\n", ""),
        ("\\begin{x}\n", ""), ("\\usepackage" + " " * 90_000, ""), ("\\twocolumn[", "]"), ("\\x{", "}"), ("\\input{", ""),
    ],
)  # fmt: skip
def test_a_sample_made_to_take_forever_takes_a_moment(unit: str, end: str) -> None:
    """Work in proportion to the text: with the square of it, 100 KB would keep the server busy for minutes."""
    times = 100_000 // len(unit + end)
    text = unit * times + end * times
    began = time.process_time()
    for hostile in (sample("\\title{A}", preamble=text), sample(f"{text}\n\\title{{A}}\n\\maketitle")):
        if read_sample(hostile) is not None:
            m = mapped(hostile, styles={"conf": text})
            sanitize_template_files({"main.tex": m.main.encode(), "conf.cls": text.encode()})
    assert time.process_time() - began < 8


def test_files_that_input_one_another_are_read_once() -> None:
    files = {f"{name}.tex": f"{name} words.\n" + f"\\input{{{other}}}\n" * 30 for name, other in ("ab", "bc", "cd", "da")}
    m = mapped(sample("\\title{A}\n\\maketitle\n\\input{a}\n\\input{a}"), files)
    assert len(" ".join(notes(m)["left_out"])) < 200


def test_the_abstract_stays_where_the_class_wants_it() -> None:
    before = mapped(sample("\\title{A}\n\\begin{abstract}Words.\\end{abstract}\n\\keywords{one, two}\n\\maketitle"))
    assert body(before).splitlines()[1:] == ["@@ORANGE_AUTHORS@@", "@@ORANGE_ABSTRACT@@", "@@ORANGE_KEYWORDS@@", "\\maketitle"]
    assert before.front.keywords == ["\\keywords{", "comma", "}"]
    after = mapped(sample("\\title{A}\n\\maketitle\n\\abstract{Words.}"))
    assert body(after).endswith("\\maketitle\n@@ORANGE_ABSTRACT@@") and after.front.abstract == ["\\abstract{", "}"]
    assert after.front.keywords is None and "no_place_for_keywords" in notes(after)


@pytest.mark.parametrize(
    ("keywords", "expected"),
    [
        ("\\keywords{First \\and Second}", ["\\keywords{", "and", "}"]),
        ("\\begin{keyword}one \\sep two\\end{keyword}", ["\\begin{keyword}", "sep", "\\end{keyword}"]),
        ("\\begin{IEEEkeywords}one; two\\end{IEEEkeywords}", ["\\begin{IEEEkeywords}", "semicolon", "\\end{IEEEkeywords}"]),
    ],
)
def test_keywords_inside_the_abstract_and_their_separator(keywords: str, expected: list[str]) -> None:
    m = mapped(sample(f"\\title{{A}}\n\\maketitle\n\\begin{{abstract}}Words.\n{keywords}\n\\end{{abstract}}"))
    assert m.front.keywords == expected and "no_place_for_keywords" not in notes(m)
    assert body(m).endswith("@@ORANGE_ABSTRACT@@")  # the build writes them into the abstract


def test_the_title_block_in_the_preamble_and_in_files_of_its_own() -> None:
    preamble = "\\usepackage{conf}\n\\newcommand{\\mytitle}{\\title}\n\\title[Short]{A Made Up Study}\n\\author{Janet Roebling \\and John Doe}\n\\date{May 2020}"
    m = mapped(sample("\\maketitle\n\\input{abs}\n\\input{missing}", preamble=preamble), {"abs.tex": "\\begin{abstract}Words.\\end{abstract}"})
    head = m.main.partition("\\begin{document}")[0]
    assert "\\title@@ORANGE_TITLE_OPTION@@{@@ORANGE_TITLE@@}" in head and "\\author{@@ORANGE_AUTHORS@@}" in head
    assert "\\newcommand{\\mytitle}{\\title}" in head and "\\usepackage{conf}" in head  # what is no title block stays
    assert "\\date{}" in head and "May 2020" not in m.main
    assert body(m) == "\\maketitle\n@@ORANGE_ABSTRACT@@"
    assert "\\input" in " ".join(notes(m)["left_out"])


def test_what_is_commented_out_or_in_iffalse_is_not_the_sample() -> None:
    text = sample("\\iffalse\n\\title{Old}\n\\fi\n% \\title{Older}\n\\title{A}\n\\maketitle")
    assert "Old" not in view(text)
    m = mapped(text)
    assert body(m).count("\\title") == 1 and "Old" not in body(m)
    assert read_sample("% \\documentclass{conf}\n\\begin{document}") is None
    assert read_sample("\\documentclass{conf}\nno document") is None


def test_a_title_block_across_both_columns() -> None:
    m = mapped(
        sample("\\twocolumn[\n\\title{A}\n\\author{Janet Roebling \\and John Doe}\n\\vskip 0.3in plus 1pt\n\\maketitle\nLoose words of the sample.\n]\n\\begin{abstract}W\\end{abstract}")
    )
    assert "\\twocolumn[" in body(m) and "\\vskip 0.3in plus 1pt" in body(m)
    assert body(m).index("]") < body(m).index("@@ORANGE_ABSTRACT@@")
    assert "Loose words" not in m.main and any("Loose words" in x for x in notes(m)["left_out"])


def test_an_environment_around_the_whole_text_is_closed_after_it() -> None:
    m = mapped(sample("\\begin{CJK*}{UTF8}{gbsn}\n\\begin{frontmatter}\n\\title{A}\n\\end{frontmatter}", rest=ONE + "\\end{CJK*}\n"))
    assert body(m).startswith("\\begin{CJK*}{UTF8}{gbsn}\n\\begin{frontmatter}")
    tail = m.main.partition("@@ORANGE_BACKMATTER@@")[2]
    assert "\\end{CJK*}" in tail and "frontmatter" not in tail and m.main.count("\\end{frontmatter}") == 1


def test_running_heads_and_their_short_title() -> None:
    m = mapped(sample("\\title{A}\n\\titlerunning{Short Made Up}\n\\authorrunning{J. Roe et al.}\n\\author{Janet Roebling}\n\\maketitle"))
    assert (m.front.short_title, m.front.short_authors) == ("\\titlerunning{", "\\authorrunning{")
    assert body(m).count("@@ORANGE_RUNNING@@") == 1 and "J. Roe" not in m.main and "Short Made Up" not in m.main
    acm = mapped(sample("\\title{A}\n\\maketitle", preamble="\\renewcommand{\\shortauthors}{Roe et al.}"))
    assert acm.front.short_authors == "\\renewcommand{\\shortauthors}{" and "Roe et al." not in acm.main
    ieee = mapped(sample("\\title{A}\n\\markboth{Journal of Made Up Things}{Roe}\n\\maketitle"))
    assert "Made Up" not in ieee.main and ieee.front.short_title is None


def test_made_up_values_of_the_sample_are_taken_out_and_listed() -> None:
    m = mapped(sample("\\title{A}\n\\acmConference[C '20]{Made Up}{May 2020}{Utopia}\n\\received{1 May 2020}\n\\ccsdesc[500]{Things}\n\\maketitle", preamble="\\setcopyright{acmlicensed}"))
    assert "2020" not in m.main and "Things" not in m.main and "setcopyright" not in m.main
    assert set(notes(m)["sample_values_removed"]) >= {"\\acmConference", "\\received", "\\setcopyright"}
    assert "ccs_concepts" in notes(m)


def test_what_the_sample_has_after_its_first_heading_is_named_only_when_a_venue_may_ask_for_it() -> None:
    rest = (
        "\\section{Introduction}\n\\section{Method}\n\\section*{Reproducibility Statement}\n\\input{checklist}\n"
        "\\begin{acks}Thanks.\\end{acks}\n\\bibliography{refs}\n\\appendix\n\\section{Proofs}\n"
    )
    m = mapped(sample("\\title{A}\n\\maketitle", rest=rest))
    asked = notes(m)["after_first_heading"]
    assert "Reproducibility Statement" in asked and "checklist" in " ".join(asked)
    assert not any(word in asked for word in ("Introduction", "Method", "Proofs"))
    assert "after_first_heading" not in notes(mapped(sample("\\title{A}\n\\maketitle")))


def test_a_heading_that_is_a_command_is_named_with_the_words_of_the_class() -> None:
    cls = "\\newcommand\\ackname{Acknowledgements}\n\\def\\discintname{Disclosure of Interests.}\n\\newenvironment{credits}{}{}"
    rest = "\\section{One}\n\\begin{credits}\n\\subsubsection{\\ackname} Thanks.\n\\subsubsection{\\discintname} None.\n\\end{credits}\n\\bibliography{refs}\n"
    text = sample("\\title{A}\n\\maketitle", rest=rest)
    for m in (mapped(text, styles={"conf": cls}), mapped(text, tex_live={"conf.cls": cls})):
        assert notes(m)["after_first_heading"] == ["Disclosure of Interests"]


def test_what_a_class_says_of_itself_when_the_paper_says_nothing() -> None:
    cls = (
        "\\newcommand\\acmConference[4][]{\\gdef\\@conf{#2}}\n\\acmConference[Conference'17]{Conference'17}{July 2017}{Utopia}\n"
        "\\def\\acmISBN#1{\\gdef\\@isbn{#1}}\n\\acmISBN{978-x-xxxx}\n\\acmDOI{10.1145/nnn}\n\\acmYear{\\the\\year}\n% \\received{1 May}\n"
    )
    shown = ("Conference'17", "July 2017", "978-x-xxxx").__contains__
    main = "\\documentclass{conf}\n\\begin{document}\n\\end{document}"
    assert class_values(main, [cls], shown) == ["\\acmConference (Conference'17 / July 2017)", "\\acmISBN (978-x-xxxx)"]
    own = main.replace("\\begin{document}", "\\acmConference[C '27]{C}{May 2027}{Here}\n%\\acmISBN{1}\n\\begin{document}")
    assert class_values(own, [cls], shown) == ["\\acmISBN (978-x-xxxx)"]  # what the user wrote is the paper's own


def test_a_title_with_options_has_no_place_for_the_short_title() -> None:
    """Elsevier's cas classes: a short title in the bracket stopped every build."""
    assert body(mapped(sample("\\title[mode = title]{A Sample}\n\\maketitle"))).startswith("\\title{@@ORANGE_TITLE@@}")
    assert body(mapped(sample("\\title[A Short One]{A Sample}\n\\maketitle"))).startswith("\\title@@ORANGE_TITLE_OPTION@@{@@ORANGE_TITLE@@}")


def test_a_second_title_block_in_english_is_an_open_place() -> None:
    m = mapped(
        sample(
            "\\title{样稿}\n\\begin{abstract}字。\\end{abstract}\n\\keywords{一}\n\\englishtitle{A Sample}\n\\begin{englishabstract}W\\end{englishabstract}\n\\maketitle",
            cls="ctexart",
        )
    )
    assert notes(m)["english_title_abstract"] == ["\\englishtitle", "englishabstract"]
    assert m.languages[0] == "zh-CN" and m.engine == "xelatex" and "A Sample" not in m.main


@pytest.mark.parametrize(
    ("front", "styles", "bst", "style", "asked"),
    [
        ("\\bibliographystyle{used}", {}, ["used", "other"], "used", False),
        ("", {"conf": "\\bibliographystyle{own}"}, ["own"], "-", False),  # a second one would break every citation
        ("% \\bibliographystyle{commented}", {}, [], "commented", False),
        ("", {}, ["only"], "only", True),
        ("", {}, ["one", "two"], "unsrt", True),
    ],
)
def test_the_reference_style(front: str, styles: dict[str, str], bst: list[str], style: str, asked: bool) -> None:
    m = mapped(sample("\\title{A}\n\\maketitle", rest=f"\\section{{One}}\n{front}\n\\bibliography{{refs}}\n"), styles=styles, bst=bst)
    assert m.style == style and ("style_unknown" in notes(m)) is asked


def test_the_reference_style_of_a_class_in_tex_live() -> None:
    text = sample("\\title{A}\n\\maketitle", rest="\\section{One}\n\\bibliography{refs}\n")
    assert mapped(text, tex_live={"conf.cls": "\\bibliographystyle{own}"}).style == "-"
    assert mapped(text, tex_live={"conf.cls": "% \\bibliographystyle{own}", "conf.bst": ""}).style == "conf"


def test_switches_between_the_versions_are_named_with_their_line() -> None:
    styles = {"conf": "\\newif\\iffinal\n\\def\\conffinal{\\finaltrue}\n\\DeclareOption{review}{}", "conf2": ""}
    text = sample("\\title{A}\n\\maketitle", preamble="\\usepackage[review]{conf}\n%\\conffinal\n% \\unknowncommand", cls="article")
    main = mapped(text, styles=styles).main
    found = switches(main, styles)
    line = next(n for n, x in enumerate(main.splitlines(), 1) if x == "%\\conffinal")
    assert any(x.startswith(f"{line}: %\\conffinal") for x in found) and any("[review]" in x for x in found)
    assert not any("unknowncommand" in x for x in found)
    assert list(in_use(text, styles)) == ["conf"]


def test_environments_of_the_class_may_be_used_in_sections() -> None:
    styles = {"conf": "\\newtheorem{claim}{Claim}\n\\newenvironment{steps}{}{}\n\\newenvironment{bad env}{}{}"}
    assert mapped(sample("\\title{A}\n\\maketitle"), styles=styles).environments == ["claim", "steps"]


@pytest.mark.parametrize(
    ("package", "reason"), [("\\usepackage[style=ieee]{biblatex}", "biblatex"), ("\\usepackage{luatexja-fontspec}", "lualatex"), ("", None)]
)
def test_samples_that_orange_cannot_build_say_why(package: str, reason: str | None) -> None:
    found = read_sample(sample("\\title{A}\n\\author{Anonymous}", preamble=package, options="[review]"))
    assert found is not None and (found.reason, found.anonymous, found.options) == (reason, True, "review")
    assert found.bibliography == "plain"


def test_orange_s_own_lines_stand_where_they_must() -> None:
    lines = mapped(sample("\\title{A}\n\\maketitle", preamble="\\usepackage[latin1]{inputenc}")).main.splitlines()
    assert lines[0] == "@@ORANGE_HEADER@@" and "\\usepackage[utf8]{inputenc}" in lines
    assert lines[lines.index("\\begin{document}") - 1] == "@@ORANGE_PREAMBLE@@"
    rest = "\n".join(lines).partition("@@ORANGE_BODY@@")[2]
    assert re.sub(r"\s", "", rest) == "@@ORANGE_BACKMATTER@@\\end{document}"


def test_authors_whom_the_user_wrote_into_the_template_are_taken_out_of_it() -> None:
    text = mapped(sample("\\title{A}\n\\author[1]{Janet Roebling}\n\\affil[1]{Nowhere}\n\\maketitle", preamble="\\newcommand\\authorfont{\\bfseries}\n\\setlength\\affilsep{2em}")).main
    assert text.count("@@ORANGE_AUTHORS@@") == 1 and without_authors(text) == text
    own = {
        "@@ORANGE_AUTHORS@@": "\\author*[1,2]{Ada Lovelace}\\email{ada@place.example}\n\\SetAuthors{Ada\\affil{1}\\CorrespondingAuthor{ada@place.example}}\n"
        "\\begin{authorlist}\nAda Lovelace\n\\end{authorlist}\n\\affil[1]{\\orgname{Place} % a comment\n}@@ORANGE_AUTHORS@@",
        "\\title{@@ORANGE_TITLE@@}": "\\title{@@ORANGE_TITLE@@\\thanks{For Ada.}}\n\\markboth{@@ORANGE_TITLE@@}{Lovelace: On engines}",
    }
    changed = text
    for old, new in own.items():
        assert old in changed
        changed = changed.replace(old, new)
    found = without_authors(changed)
    assert not re.search(r"Ada|Lovelace|Place|place|Journal|authorlist|author\*", found), found
    assert [line for line in found.splitlines() if line.strip()] == [line for line in text.splitlines() if line.strip()]
    assert without_authors("\\author{@@ORANGE_AUTHORS@@}") == "\\author{@@ORANGE_AUTHORS@@}"


@pytest.mark.parametrize(
    ("line", "left"),
    [
        ("\\author{\\large @@ORANGE_AUTHORS@@}", None),  # formatting names nobody and stays
        ("\\author{\\fontsize{12pt}{14pt}\\selectfont @@ORANGE_AUTHORS@@\\vspace{-2em}}", None),
        ("\\author{\\begin{tabular}{c}@@ORANGE_AUTHORS@@\\end{tabular}}", None),
        ("\\author{\\IEEEauthorblockN{@@ORANGE_AUTHORS@@}}", None),
        ("\\author{@@ORANGE_AUTHORS@@ \\and Ada}", "\\author{@@ORANGE_AUTHORS@@}"),
        ("\\author[Ada]{@@ORANGE_AUTHORS@@\\thanks{Supported by the Engine Fund}}", "\\author{@@ORANGE_AUTHORS@@}"),
        ("\\author{\\large 王伟 @@ORANGE_AUTHORS@@}", "\\author{@@ORANGE_AUTHORS@@}"),
        ("\\begin{authorlist}\nAda\n@@ORANGE_AUTHORS@@\n\\end{authorlist}", "\\begin{authorlist}@@ORANGE_AUTHORS@@\\end{authorlist}"),
    ],
)
def test_the_author_command_of_a_template_stays_around_the_marker(line: str, left: str | None) -> None:
    """Without it "Anonymous Authors" stood in the preamble, and neither the paper nor the copy for the self-check was built."""
    assert without_authors(f"\\title{{A}}\n{line}\n\\begin{{document}}") == f"\\title{{A}}\n{left or line}\n\\begin{{document}}"


def test_a_length_of_the_author_block_is_no_author() -> None:
    lengths = ("\\setlength\\affilsep{2em}", "\\setlength{\\affilsep}{2em}", "\\addtolength\\authorskip{1em}")
    front = "\\title{A}\n\\author{Janet Roebling}\n"
    for length in lengths:
        for text in (sample(front + "\\maketitle", preamble=length), sample(front + length + "\n\\maketitle")):
            main = mapped(text).main
            assert main.count(length) == 1 and main.count("@@ORANGE_AUTHORS@@") == 1 and "Roebling" not in main, main
            assert main.index("\\begin{document}") < main.index("@@ORANGE_AUTHORS@@")
