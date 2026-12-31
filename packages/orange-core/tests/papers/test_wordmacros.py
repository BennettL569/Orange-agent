r"""The one pass over the macros of a paper (``papers/wordmacros.py``): what TeX would leave of the text."""

from __future__ import annotations

import time

import pytest
from orange_core.papers.wordmacros import expand, read_main
from orange_core.papers.wordscan import PRIVATE, Store, normalised

HANDLED = frozenset("ref label caption begin end includegraphics hspace multicolumn section relax".split())


def expanded(text: str, main: str = "") -> tuple[str, list[int | None], list[str]]:
    store = Store()
    reported: list[str] = []
    out = expand(normalised(text, "f", store), HANDLED, lambda token, _place, _code: reported.append(token), read_main(main, store))
    assert len(out.lines) == out.text.count("\n") + 1
    marks = [(at, store.item(char)) for at, char in enumerate(out.text) if PRIVATE.match(char)]
    out.edit([(at, at + 1, item.source.text) for at, item in marks if item.kind == "condition"])  # to see where they stand: they do not print
    return store.restored(out).text, [line for _, line in out.lines], reported


@pytest.mark.parametrize(
    ("text", "result"),
    [
        # every macro, also those pandoc could expand
        ("\\newcommand{\\R}{\\mathbb{R}}$\\R$", "$\\mathbb{R}$"),
        ("\\DeclareMathOperator*{\\am}{arg\\,max}$\\am_x$", "$\\operatorname*{arg\\,max}_x$"),
        ("\\newcommand{\\massfraction}{0.42}It is \\massfraction.", "It is 0.42."),
        ("\\newcommand{\\res}[2]{#1 & #2}\\begin{tabular}{cc}\\res{1}{2}\\end{tabular}", "\\begin{tabular}{cc}1 & 2\\end{tabular}"),
        ("\\newcommand{\\note}[1]{}a \\note{private} b", "a  b"),
        ("\\newcommand{\\once}{first\\renewcommand{\\once}{later}}\\once, \\once", "first, later"),
        # a condition in a macro is decided where the macro is used
        ("\\newif\\ifan\\antrue\\newcommand{\\an}[2]{\\ifan #1\\else #2\\fi}\\an{link}{author}", "link"),
        ("\\newif\\ifd\\dfalse\\newcommand{\\dn}[1]{\\ifd (DRAFT #1)\\fi}a\\dn{private} b", "a b"),
        ("\\newif\\ifl\\lfalse\\ifl a \\\\else & b \\\\fi c\\else short\\fi.", "short."),
        # \\xspace where it is a space (none in a formula, which is known later), and letters outside of ASCII after a name
        ("\\newcommand{\\o}{R\\xspace}\\o is, \\o, \\o{} \\o在", "R\\xspace is, R, R{} R\\xspace 在"),
        ("\\newcommand{\\o}{\\textsc{R}}看\\o 在大", "看\\textsc{R}在大"),
        ("\\newcommand{\\k}{\\bf}\\k évaluation", "\\bf évaluation"),
        ("\\newcommand{\\z}{在大\n  多数 a\n b}\\z", "在大多数 a b"),
        # an own column type in a repeated one, a macro in the text of a column
        ("\\newcolumntype{C}{>{\\$}r}\\begin{tabular}{l*{2}{C}}\\end{tabular}", "\\begin{tabular}{l*{2}{>{\\$}r}}\\end{tabular}"),
        ("\\newcommand{\\u}{ kg}\\begin{tabular}{r<{\\u}}\\end{tabular}", "\\begin{tabular}{r<{ kg}}\\end{tabular}"),
        # inline code in the text is protected whatever stands in it
        ("\\verb|Issue #1 is 100% fixed| b", "\\texttt{Issue\\ \\#1\\ is\\ 100\\%\\ fixed} b"),
        ("\\newcommand{\\see}[1]{\\ref{#1}}\\newcommand{\\both}[2]{\\see{#1}--\\see{#2}}\\both{a}{b}", "\\ref{a}--\\ref{b}"),
        ("\\newcommand{\\n}[2][d]{(#1,#2)\\ref{x}}\\n{a} \\n[b]{c} \\n x", "(d,a)\\ref{x} (b,c)\\ref{x} (d,x)\\ref{x}"),
        # what pandoc does not know: a macro defined twice, and the definitions of xparse
        ("\\newcommand{\\a}[1]{one #1}\\a{x}\\renewcommand{\\a}[1]{two #1}\\a{y}", "one xtwo y"),
        ("\\NewDocumentCommand{\\a}{O{d} m}{(#1,#2)}\\a{x}\\a[y]{z}\\DeclareDocumentCommand\\b{}{B}\\b", "(d,x)(y,z)B"),
        # what LaTeX itself reads stays where it is
        ("\\renewcommand{\\thetable}{S\\arabic{table}}a", "\\renewcommand{\\thetable}{S\\arabic{table}}a"),
        ("\\newcommand{\\s}{\\ref{s}}\\renewcommand{\\s}{S}\\s", "S"),
        ("\\providecommand{\\ref}[1]{?}\\ref{a}", "\\ref{a}"),
        # words do not fuse, spaces are those of TeX
        ("\\newcommand{\\t}[1]{\\textbf{\\bf#1}\\label{a}}\\t{words}", "\\textbf{\\bf words}\\label{a}"),
        ("\\newcommand{\\w}{\\label{q}\\bf}\\w text", "\\label{q}\\bf text"),
        ("\\newcommand{\\s}{\\ref{s}}\\s and \\s{} and \\s\nso", "\\ref{s}and \\ref{s}{} and \\ref{s}so"),
        ("\\newcommand{\\shut}{\\egroup}\\newcommand{\\blk}[1]{\\bgroup #1\\shut}\\blk{one} two", "{one} two"),
        ("\\newcommand{\\up}{\\ifx\\a\\b\\fi}\\newif\\ifd\\newcommand{\\todo}[1]{\\ref{#1}\\ifd x\\fi}\\todo{a} b", None),
        # a line that only defines something is no line, and no paragraph break
        ("We see that\n\\newcommand{\\here}{\\ref{a}}\nthis holds.", "We see that\nthis holds."),
        ("We see\n\n\\newcommand{\\here}{\\ref{a}}\nthis.", "We see\n\nthis."),
        ("a\n\\newcommand{\\long}[1]{%\n  \\ref{#1}\n\n  tail}\n\\long{x}", "a\n\\ref{x}\\par tail"),
        # groups: braces, commands, environments, table cells
        ("\\newcommand{\\q}{\\ref{o}}{\\renewcommand{\\q}{in}\\q}\\q", "{in}\\ref{o}"),
        (
            "\\newcommand{\\vv}{\\ref{g}}\\newcommand{\\open}{\\bgroup}\\newcommand{\\shut}{\\egroup}"
            "\\newcommand{\\blk}[1]{\\open\\renewcommand{\\vv}{#1}\\vv\\shut}\\blk{Local} \\vv",
            "{Local} \\ref{g}",
        ),
        ("\\newcommand{\\q}{\\ref{o}}\\begin{center}\\renewcommand{\\q}{in}\\q\\end{center}\\q", "\\begin{center}in\\end{center}\\ref{o}"),
        (
            "\\newcommand{\\bt}{\\begin{table}}\\newcommand{\\et}{\\end{table}}\\newcommand{\\q}{\\ref{o}}\\bt\\renewcommand{\\q}{in}\\q\\et\\q",
            "\\begin{table}in\\end{table}\\ref{o}",
        ),
        (
            "\\newcommand{\\q}{\\ref{o}}\\begin{tabular}{cc}\\renewcommand{\\q}{in}\\q&\\q\\\\\\q\\end{tabular}",
            "\\begin{tabular}{cc}in&\\ref{o}\\\\\\ref{o}\\end{tabular}",
        ),
        ("\\newcommand{\\q}[1]{\\ref{o}#1}\\q{{\\renewcommand{\\q}[1]{in}\\q{}}}\\q{}", "\\ref{o}{in}\\ref{o}"),
        # environments of the paper
        ("\\newenvironment{eq}[1]{\\begin{equation}\\label{#1}}{\\end{equation}}\\begin{eq}{e}x\\end{eq} t", "\\begin{equation}\\label{e}x\\end{equation} t"),
        (
            "\\newcommand{\\lab}{Outer \\ref{x}}\\newenvironment{alt}{\\renewcommand{\\lab}{Inner}}{}\\begin{alt}\\lab\\end{alt} \\lab",
            "Inner Outer \\ref{x}",
        ),
        ("\\newenvironment{c}{\\begin{center}\\newcommand{\\k}{\\ref{i}}}{\\k\\end{center}}\\begin{c}m\\end{c}", "\\begin{center}m\\ref{i}\\end{center}"),
        # conditions
        ("\\newif\\ifa\\atrue \\ifa yes\\else no\\fi, \\afalse\\ifa yes\\else no\\fi.", "yes, no."),
        ("\\newif\\ifa{\\atrue\\ifa y\\fi}\\ifa y\\else n\\fi", "{y}n"),
        ("\\newif\\ifa\\iffalse x \\ifa q\\else r\\fi \\newcommand{\\z}{\\ref{1}}\\fi\\z", "\\z"),
        ("\\iftrue\\newcommand{\\z}{\\ref{1}}\\else\\newcommand{\\z}{\\ref{2}}\\fi\\z", "\\ref{1}"),
        ("\\ifdefined\\foo y\\else n\\fi\\newcommand{\\foo}{\\ref{a}}\\ifdefined\\foo y\\else n\\fi", "ny"),
        # column types and picture widths, those in force at the place
        (
            "\\newcolumntype{Y}[1]{>{\\bf}p{#1}}\\newcolumntype{Z}{Y{2cm}c}\\begin{tabular}{lZ@{Z}}\\multicolumn{2}{Z}{a}\\end{tabular}"
            "{\\newcolumntype{Z}{r}\\begin{tabular*}{1cm}{Z}\\end{tabular*}}",
            "\\begin{tabular}{l>{\\bf}p{2cm}c@{Z}}\\multicolumn{2}{>{\\bf}p{2cm}c}{a}\\end{tabular}{\\begin{tabular*}{1cm}{r}\\end{tabular*}}",
        ),
        ("\\newcommand{\\w}{2cm}{\\renewcommand{\\w}{3cm}\\includegraphics[width=\\w]{a}}", "{\\includegraphics[width=3cm]{a}}"),
        # a macro is the whole argument of the command before it
        ("\\newcommand{\\v}{\\mathbf{x}}$\\hat\\v\\frac1\\v\\frac12 x_\\v+\\hat{\\v}$", "$\\hat{\\mathbf{x}}\\frac{1}{\\mathbf{x}}\\frac12 x_\\mathbf{x}+\\hat{\\mathbf{x}}$"),
        ("\\newcommand{\\i}{^{-1}}$K^\\i+K\\i$", "$K^{^{-1}}+K^{-1}$"),
        # units: the paper's own macros and declarations, but siunitx's meaning of a name
        ("\\newcommand{\\u}{\\kilo\\metre}\\newcommand{\\second}{2nd}\\DeclareSIUnit\\q{Q}\\SI{3}{\\u\\per\\second} \\si{\\mega\\q}", "\\SI{3}{km~s^{-1}} \\si{MQ}"),
        ("\\newcommand{\\len}[1]{\\SI{#1}{\\metre}}\\len{\\SI{2}{\\gram}}", "\\SI{\\SI{2}{g}}{m}"),
        # nothing in front of a bracket that would take it
        ("\\newcommand{\\n}[1]{}\\item \\n{x} [a] \\\\\\n{x} [b]", "\\item {} [a] \\\\{} [b]"),
        # \\X begins an environment only when an \\endX ends it
        ("\\newenvironment{big}{\\center\\Large}{\\endcenter}\\begin{big}a\\end{big}{\\center b}", "\\begin{center}\\Large a\\end{center}{\\center b}"),
        ("\\theorem a\\endtheorem{\\theorem b}\\theorem c\\end{theorem}", "\\begin{theorem} a\\end{theorem}{\\theorem b}\\begin{theorem} c\\end{theorem}"),
        ("\\newenvironment{o}{\\begin{quote}}{\\end{quote}}\\o a\\end{quote}\\o b\\endo", "\\begin{quote} a\\end{quote}\\begin{quote} b\\end{quote}"),
        ("\\newtheorem{note}{Note}\\newenvironment{o}{\\note}{\\endnote}\\begin{o}a\\end{o}", "\\newtheorem{note}{Note}\\begin{note} a\\end{note}"),
        # conditions that the text itself decides
        ("\\newcommand{\\c}[2][]{\\ifx\\relax#1\\relax n\\else y\\fi#2}\\c{1}\\c[A]{2}", "n1y2"),
        ("\\newcommand{\\c}[1]{\\ifx\\empty#1\\empty n\\else y\\fi}\\c{}\\c{ab}", "ny"),
        ("\\newcommand{\\e}{}\\ifx\\e\\empty y\\else n\\fi\\ifx a b\\else c\\fi", "yc"),
        ("\\newcommand{\\c}[1]{\\ifthenelse{\\equal{#1}{}}{n}{y}\\ifthenelse{\\not\\equal{#1}{a}}{n}{y}}\\c{}\\c{a}\\c{b}", "nnyyyn"),
        ("\\newcommand{\\m}{long}\\ifthenelse{\\equal{\\m}{long}}{y}{n}\\IfStrEq{\\m}{x}{y}{n}\\ifstrequal{\\m}{long}{y}{n}", "ynn"),
        ("\\newcommand{\\a}{x  y}\\newcommand{\\b}{x y}\\ifx\\a\\b y\\else n\\fi\\ifstrequal{x  y}{x y}{y}{n}\\ifstrequal{\\url{a%b}}{\\url{a%b}}{y}{n}", "yyy"),
        ("\\ifstrequal{a\n\nb}{a b}{y}{n}\\ifstrequal{a\n b}{a b}{y}{n}\\newcommand{\\a}{a\n\nb}\\newcommand{\\b}{a b}\\ifx\\a\\b y\\else n\\fi", "nyn"),
        ("\\DeclareRobustCommand{\\a}{}\\newcommand{\\b}[1][]{}\\newcommand*{\\c}[1]{}\\newcommand{\\d}[1]{}\\ifx\\a\\empty y\\else n\\fi\\ifx\\b\\empty y\\else n\\fi\\ifx\\c\\d y\\else n\\fi", "nnn"),
        ("\\newcommand{\\a}[1]{#1}\\ifthenelse{\\equal{\\a{x} z}{}}{y}{n}\\ifthenelse{\\equal{\\ref{x}}{}}{y}{n}", "nn"),
        ("\\ifblank{ }{y}{n}\\ifstrempty{ }{y}{n}\\ifblank{\\foo}{y}{n}\\IfBlankTF{a}{y}{n}", "ynnn"),
        ("\\newboolean{a}\\ifthenelse{\\boolean{a}}{y}{n}\\setboolean{a}{true}\\ifthenelse{\\boolean{a}}{y}{n}\\ifthenelse{\\NOT\\boolean{a}}{y}{n}\\ifa y\\fi", "nyny"),
        ("\\newbool{a}\\ifbool{a}{y}{n}{\\booltrue{a}\\ifbool{a}{y}{n}}\\ifbool{a}{y}{n}\\notbool{a}{y}{n}\\setbool{a}{true}\\ifbool{a}{y}{n}", "n{y}nyy"),
        ("\\newtoggle{a}\\newif\\ifa\\atrue\\iftoggle{a}{y}{n}\\toggletrue{a}\\iftoggle{a}{y}{n}\\nottoggle{a}{y}{n}\\settoggle{a}{false}\\iftoggle{a}{y}{n}", "nynn"),
        ("\\newif\\iftogglex\\togglextrue\\iftogglex y\\else n\\fi", "y"),
        ("\\newcommand{\\m}{}\\newcommand{\\n}{a}\\ifdef{\\m}{y}{n}\\ifundef{\\m}{y}{n}\\ifdefempty{\\m}{y}{n}\\ifdefempty\\n{y}{n}\\notblank{ }{y}{n}", "ynynn"),
        ("$a \\iff b$ \\ifshortpaper c", "$a \\iff b$ \\ifshortpaper c"),
        # the name of a switch may be a macro, and so may what it is set to
        ("\\newtoggle{a}\\newcommand{\\m}{a}\\toggletrue{\\m}\\iftoggle{a}{y}{n}\\iftoggle{\\m}{y}{n}", "yy"),
        ("\\newbool{a}\\newcommand{\\nottrue}{false}\\setbool{a}{\\nottrue}\\ifbool{a}{y}{n}\\newboolean{b}\\setboolean{b}{TRUE}\\ifb y\\fi", "ny"),
        ("\\newif\\ifa{\\atrue\\newif\\ifb}\\ifa y\\else n\\fi\\newif{\\ifc}\\ctrue\\ifc y\\fi", "{}ny"),
        # an environment is a command, too
        ("\\newenvironment{m}{}{}\\ifdef{\\m}{y}{n}\\ifdefined\\m y\\else n\\fi", "yy"),
        # the switches of the engines end with \\fi, whatever stands behind them
        ("\\iftrue y\\else\\ifpdf{a}{b}c\\fi n\\fi", "y"),
        # an argument that is one space is something, and a space behind the name of a macro is none
        ("\\newcommand{\\c}[1]{\\ifx\\empty#1\\empty n\\else y\\fi\\ifx\\empty #1\\empty n\\else y\\fi}\\c{ }\\c{}", "yynn"),
        ("\\newcommand{\\m}{a}\\ifthenelse{\\equal{\\m b}{ab}}{y}{n}\\ifthenelse{\\equal{\\m{} b}{a%\n b}}{y}{n}", "yn"),
        ("\\newcommand{\\c}[1]{\\ifstrempty{\\relax#1}{y}{n}\\ifstrequal{\\relax#1}{\\relax}{y}{n}\\ifstrequal{\\relax #1}{\\relax}{y}{n}}\\c{ }\\c{}", "nnnnyy"),
        ("\\ifstrequal{\\foo bar}{\\foobar}{y}{n}\\ifstrequal{\\foo bar}{\\foo  bar}{y}{n}", "ny"),
        # inline code with an argument inside
        ("\\newcommand{\\c}[1]{\\verb|#1|\\ref{a}}\\c{x}", "\\verb|x|\\ref{a}"),
    ],
)  # fmt: skip
def test_text_after_the_macros(text: str, result: str | None) -> None:
    found, _, reported = expanded(text)
    if result is None:
        result = "\\ref{a} b"
        found = found[found.index("\\ref") :]
    assert (found, reported) == (result, [])


@pytest.mark.parametrize(
    ("text", "result", "tokens"),
    [
        ("\\ifdefined\\foreignname y\\else n\\fi", "n", ["\\ifdefined\\foreignname"]),
        ("\\newcommand{\\n}[1]{\\ref{#1}}a \\n\n\nb", "a \\texttt{\\textbackslash{}n}\n\nb", ["\\n"]),
        ("\\NewDocumentCommand{\\j}{s m}{\\ref{#2}}\\j{b}.", "\\NewDocumentCommand{\\j}{s m}{\\ref{#2}}\\j{b}.", ["\\j"]),
        ("\\newcommand{\\x}{\\label{a}\\x\\x\\x}\\x", "\\texttt{\\textbackslash{}x}", ["\\x"]),
        ("\\ifnum1>0 a\\else b\\fi c", "\\ifnum1>0 a\\else b\\fi c", ["\\ifnum"]),
        ("\\ifx\\foo\\baz a\\else b\\fi", "\\ifx\\foo\\baz a\\else b\\fi", ["\\ifx"]),
        ("\\ifthenelse{\\equal{\\foo}{a}}{b}{c}\\ifthenelse{\\value{page}>1}{b}{c}", "\\ifthenelse b\\else c\\fi\\ifthenelse b\\else c\\fi", ["\\ifthenelse", "\\ifthenelse"]),
        ("\\newcommand{\\n}[1]{}\\ifthenelse{\\equal{\\n{A}}{}}{b}{c}\\IfStrEq{\\ref{a}}{1}{b}{c}", "\\ifthenelse b\\else c\\fi\\IfStrEq b\\else c\\fi", ["\\ifthenelse", "\\IfStrEq"]),
        ("\\ifx\\ref\\label a\\else b\\fi\\ifcase 1 a\\or b\\fi", "\\ifx\\ref\\label a\\else b\\fi\\ifcase 1 a\\or b\\fi", ["\\ifx", "\\ifcase"]),
        # a test of a package: LaTeX decides, and one branch counts
        ("\\ifnumcomp{1}{>}{0}{b}{c}\\ifnumodd1{b}{c}\\iflanguage{ngerman}{b}{c}", "\\ifnumcomp b\\else c\\fi\\ifnumodd b\\else c\\fi\\iflanguage b\\else c\\fi", ["\\ifnumcomp", "\\ifnumodd", "\\iflanguage"]),
        ("\\ifunknown{a}{b}{c}\\ifbool{unknown}{b}{c}", "\\ifunknown b\\else c\\fi\\ifbool b\\else c\\fi", ["\\ifunknown", "\\ifbool"]),
        ("\\IfStrEq*{a}{a}{b}{c}\\IfSubStr[2]{aba}{a}{b}{c}", "\\IfStrEq b\\else c\\fi\\IfSubStr b\\else c\\fi", ["\\IfStrEq", "\\IfSubStr"]),
        # \\equal and \\IfStrEq do not look into a robust command
        ("\\DeclareRobustCommand{\\m}{a}\\ifthenelse{\\equal{\\m}{a}}{b}{c}\\IfStrEq{\\m}{a}{b}{c}", "\\ifthenelse b\\else c\\fi\\IfStrEq b\\else c\\fi", ["\\ifthenelse", "\\IfStrEq"]),
        ("\\newif\\ifa\\ifthenelse{\\equal{\\ifa\\else x\\fi}{}}{b}{c}", "\\ifthenelse b\\else c\\fi", ["\\ifthenelse"]),
        ("\\ifthenelse{\\equal{\\hfil l}{\\hfill}}{b}{c}", "\\ifthenelse b\\else c\\fi", ["\\ifthenelse"]),
        ("\\newif\\ifa\\ifnum\\value{page}>0\\atrue\\fi\\ifdim 0.5\\textwidth<\\wd0\\atrue\\fi\\ifodd\\thepage\\atrue\\fi", "\\ifnum\\value{page}>0\\fi\\ifdim 0.5\\textwidth<\\wd0\\fi\\ifodd\\thepage\\fi", ["\\ifnum", "\\ifdim", "\\ifodd"]),
        ("\\ifpdf{a}{b}{c}d\\fi", "\\ifpdf{a}{b}{c}d\\fi", ["\\ifpdf"]),
        ("\\newcommand{\\c}[1]{\\ifx\\foo#1 a\\else b\\fi}\\textbf{\\c{ }}", "\\textbf{\\ifx\\foo  a\\else b\\fi}", ["\\ifx"]),
        # a macro in the test may hold more than the number
        ("\\newcommand{\\n}{1 yes}\\newcommand{\\m}{2}\\ifodd\\n\\else no\\fi\\ifodd\\m a\\else b\\fi", "\\ifodd1 yes\\else no\\fi\\ifodd\\m a\\else b\\fi", ["\\ifodd", "\\ifodd"]),
        # a switch of a class, too
        ("\\ifshortpaper \\begin{x}\\else\\begin{x}[a]\\fi b\\end{x} c", "\\ifshortpaper \\begin{x}\\else\\end{x}\\begin{x}[a]\\fi b\\end{x} c", ["\\ifshortpaper", "\\begin{x}"]),
        ("\\newif\\ifa\\ifshortpaper \\atrue\\fi\\ifa x\\else y\\fi", "\\ifshortpaper \\fi\\ifa x\\else y\\fi", ["\\ifshortpaper", "\\ifa"]),
        ("\\ifpdf{\\bf a}\\else{b}\\fi\\newcommand{\\w}[1]{\\ifpdf{#1} c\\fi}\\w{d}", "\\ifpdf{\\bf a}\\else{b}\\fi\\ifpdf{d} c\\fi", ["\\ifpdf", "\\ifpdf"]),
        ("\\newif\\ifa\\ifnum1>0 \\atrue\\fi\\ifa{b}\\else{c}\\fi", "\\ifnum1>0 \\fi\\ifa{b}\\else{c}\\fi", ["\\ifnum", "\\ifa"]),
        # what a condition nobody can decide says of another
        ("\\newbool{a}\\ifnum1>0 \\booltrue{a}\\fi\\ifbool{a}{b}{c}", "\\ifnum1>0 \\fi\\ifbool b\\else c\\fi", ["\\ifnum", "\\ifbool"]),
        # what is still open where the environment around it ends: pandoc would refuse the paper
        ("\\begin{quote}\\begin{center}a\\end{quote} b", "\\begin{quote}\\begin{center}a\\end{center}\\end{quote} b", ["\\begin{center}"]),
        ("\\center {a\\endcenter b", "\\begin{center} {a}\\end{center} b", ["{"]),
        # each branch of a condition begins it, and LaTeX takes one
        ("\\ifnum1>0 \\begin{x}\\else\\begin{x}[a]\\fi b\\end{x} c", "\\ifnum1>0 \\begin{x}\\else\\end{x}\\begin{x}[a]\\fi b\\end{x} c", ["\\ifnum", "\\begin{x}"]),
        (
            "\\ifnum1>0 \\begin{x}\\else\\begin{y}\\fi b\\ifnum1>0 \\end{x}\\else\\end{y}\\fi c",
            "\\ifnum1>0 \\begin{x}\\else\\end{x}\\begin{y}\\fi b\\ifnum1>0 \\else\\end{y}\\fi c",
            ["\\ifnum", "\\begin{x}", "\\ifnum", "\\end{x}"],
        ),
        ("\\ifnum1>0 \\begin{x}\\fi b\\ifnum1>0 \\end{x}\\fi c", "\\ifnum1>0 \\begin{x}\\fi b\\ifnum1>0 \\end{x}\\fi c", ["\\ifnum", "\\ifnum"]),
        ("\\newenvironment{o}{\\begin{center}\\begin{small}}{\\end{center}}\\begin{o}a\\end{o}", "\\begin{center}\\begin{small}a\\end{small}\\end{center}", ["\\begin{small}"]),
        ("\\newif\\ifa\\ifnum1>0 \\atrue\\fi\\ifa x\\else y\\fi", "\\ifnum1>0 \\fi\\ifa x\\else y\\fi", ["\\ifnum", "\\ifa"]),
    ],
)
def test_what_cannot_be_expanded_is_reported_and_stays_visible(text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text)
    assert (found, reported) == (result, tokens)


@pytest.mark.parametrize(
    ("main", "text", "result", "tokens"),
    [
        ("\\newboolean{anon}\\setboolean{anon}{true}", "\\ifthenelse{\\boolean{anon}}{Anonymous}{A Name}", "Anonymous", []),
        ("\\newif\\ifanon\\anontrue", "\\ifanon Anonymous\\else A Name\\fi{\\anonfalse\\ifanon a\\else b\\fi}", "Anonymous{b}", []),
        ("\\newtoggle{anon}\\newcommand{\\own}{x}", "\\iftoggle{anon}{a}{b}\\ifdef{\\own}{c}{d}", "bc", []),
        # said twice, in a hook or a condition: nobody knows which holds in the sections
        ("\\newif\\ifanon\\AtBeginDocument{\\anontrue}\\anonfalse", "\\ifbool{anon}{a}{b}", "\\ifbool a\\else b\\fi", ["\\ifbool"]),
        ("\\newtoggle{anon}\\ifpdf\\toggletrue{anon}\\fi", "\\iftoggle{anon}{a}{b}", "\\iftoggle a\\else b\\fi", ["\\iftoggle"]),
        ("\\ifnum1=2\\newcommand{\\own}{x}\\fi", "\\ifdefined\\own a\\else b\\fi", "\\ifdefined\\own a\\else b\\fi", ["\\ifdefined"]),
        # the main file defines a name nobody knows, or not: what depends on it is not known
        ("\\newif\\ifanon\\ifdefined\\nosuch\\anontrue\\fi", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        ("\\newif\\ifanon\\ifdefined\\section\\else\\anontrue\\fi", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        # set behind the first section: too late for that one
        ("\\newif\\ifanon\\begin{document}\\input{a}\\anontrue\\input{b}\\end{document}", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        ("\\newif\\ifanon\\newcommand{\\on}[1]{\\booltrue{#1}}\\begin{document}\\input{empty}\\on{anon}\\input{a}\\end{document}", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        # a hook is carried out where the document begins
        ("\\AtBeginDocument{\\newcommand{\\own}{x}}", "\\ifundef{\\own}{a}{b}", "b", []),
        ("\\newif\\ifanon\\newcommand{\\on}[1]{\\booltrue{#1}}\\AtBeginDocument{\\on{anon}}\\begin{document}\\input{a}\\end{document}", "\\ifanon a\\else b\\fi", "a", []),
        ("\\newboolean{anon}\\AtEndPreamble{\\setboolean{anon}{True}}", "\\ifanon a\\else b\\fi", "a", []),
        ("\\newbool{anon}\\newcommand{\\on}[1]{\\booltrue{#1}}\\begin{document}\\AtBeginDocument{\\on{anon}}\\input{a}\\end{document}", "\\ifbool{anon}{a}{b}", "a", []),
        ("\\newif\\ifanon\\AtBeginDocument{\\newcommand{\\own}{}}\\AtEndPreamble{\\ifdefined\\own\\anontrue\\fi}", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        ("\\newif\\ifanon\\iffalse\\AtBeginDocument{\\anontrue}\\fi", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
    ],
    ids=["boolean", "newif", "toggle and macro", "hook and later", "condition", "macro in a condition", "unknown name", "known name", "behind a section", "behind the first file", "macro in a hook", "hook", "hook with True", "hook in the document", "the hooks in their order", "hook not taken"],
)
def test_switches_of_the_main_file_hold_in_the_sections(main: str, text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text, main)
    assert (found, reported) == (result, tokens)


def test_every_line_keeps_its_place() -> None:
    text = "one\n\\newcommand{\\long}[1]{%\n  \\ref{#1}\n  tail\n}\nA \\long{x\ny} B\n% gone\nC\n"
    found, lines, _ = expanded(text)
    assert found.split("\n")[0] == "one" and found.split("\n")[-2] == "C"
    assert lines == [1, 6, 7, 9, 10]


def test_endless_and_deep_macros_end_soon() -> None:
    start = time.perf_counter()
    text, _, reported = expanded("\\newcommand{\\pad}[1]{\\hspace{0pt}#1}" + "\\pad{" * 550 + "words" + "}" * 550)
    assert reported and "words" in text
    text, _, reported = expanded("\\newcommand{\\a}{\\label{a}\\b\\b}\\newcommand{\\b}{\\a\\a}\\a")
    assert reported and len(text) < 1000
    doubled = "".join(f"\\newcommand{{\\{x}}}{{\\{y}\\{y}\\{y}\\{y}}}" for x, y in zip("abcdefghijklmn", "bcdefghijklmno", strict=True))
    text, _, reported = expanded(doubled + "\\newcommand{\\o}{\\ref{a}}\\a")
    assert reported and len(text) < 2_000_000
    assert time.perf_counter() - start < 5


def test_lines_after_a_comment_or_a_definition_keep_their_origin() -> None:
    text, lines, _ = expanded("One.\n  % a\n  % b\n  Four \\ref{x}\n  \\newcommand{\\q}{Q}\nSix\n\nEight \\q")
    assert text == "One.\n  Four \\ref{x}\n  Six\n\nEight Q"
    assert lines == [1, 4, 6, 7, 8]


def test_a_column_type_that_contains_itself_ends() -> None:
    before = time.perf_counter()
    expanded("\\newcolumntype{A}[1]{A{#1#1}}\\begin{tabular}{A{x}}y\\end{tabular}")
    assert time.perf_counter() - before < 5
