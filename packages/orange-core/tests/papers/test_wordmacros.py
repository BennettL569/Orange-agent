r"""The one pass over the macros of a paper (``papers/wordmacros.py``): what TeX would leave of the text."""

from __future__ import annotations

import time

import pytest
from orange_core.papers.wordmacros import expand
from orange_core.papers.wordscan import Store, normalised

HANDLED = frozenset("ref label caption begin end includegraphics hspace multicolumn section".split())


def expanded(text: str) -> tuple[str, list[int | None], list[str]]:
    store = Store()
    reported: list[str] = []
    out = expand(normalised(text, "f", store), HANDLED, lambda token, _place, _code: reported.append(token))
    assert len(out.lines) == out.text.count("\n") + 1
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
        # \\ifx compares what TeX stores: a macro with an optional argument and a robust one hold their own names
        ("\\newcommand{\\a}[1][x]{v#1}\\newcommand{\\b}[1][x]{v#1}\\ifx\\a\\b y\\else n\\fi\\ifx\\a\\a y\\else n\\fi", "ny"),
        ("\\DeclareRobustCommand{\\a}{v}\\DeclareRobustCommand{\\b}{v}\\ifx\\a\\b y\\else n\\fi", "n"),
        ("\\NewDocumentCommand\\a{m}{v}\\NewDocumentCommand\\b{m}{v}\\ifx\\a\\b y\\else n\\fi", "n"),
        ("\\newcommand{\\a}[1]{v#1}\\newcommand{\\b}[1]{v#1}\\newcommand*{\\c}[1]{v#1}\\ifx\\a\\b y\\else n\\fi\\ifx\\a\\c y\\else n\\fi", "yn"),
        ("\\newcommand{\\a}{\\it {v}  w}\\newcommand*{\\b}{\\it{v} w}\\newcommand{\\c}{\\it{v}w}\\ifx\\a\\b y\\else n\\fi\\ifx\\a\\c y\\else n\\fi", "yn"),
        ("\\newcommand{\\a}{v\n\nw}\\newcommand{\\b}{v w}\\newcommand{\\c}{v \\par w}\\ifx\\a\\b y\\else n\\fi\\ifx\\a\\c y\\else n\\fi", "ny"),
        # and it compares tokens; the space after a control word is none
        ("\\newcommand{\\a}{v}\\newcommand{\\b}{v}\\ifx \\a \\b y\\else n\\fi\\ifx a a y\\else n\\fi\\ifdefined \\a y\\else n\\fi", "yny"),
        ("\\newcommand{\\o}[1]{\\ifx\\\\#1\\\\none\\else (#1)\\fi}\\o{} \\o{x} \\o{\\textbf{x}}", "none (x) (\\textbf{x})"),
        ("\\newcommand{\\a}{}\\newcommand{\\b}{v}\\ifx\\a\\empty y\\else n\\fi\\ifx\\b\\empty y\\else n\\fi\\ifx\\a\\relax y\\else n\\fi\\ifx\\b v y\\else n\\fi", "ynnn"),
        ("\\ifx\\a\\undefined y\\else n\\fi\\newcommand{\\a}{}\\ifx\\a\\undefined y\\else n\\fi\\ifx\\undefined\\a y\\else n\\fi", "ynn"),
        # defined: by the paper, by LaTeX, by Orange
        ("\\ifdefined\\textbf y\\else n\\fi\\ifdefined\\todo y\\else n\\fi", "yy"),
        ("\\newif\\ifa\\ifdefined\\atrue y\\else n\\fi\\ifdefined\\ifa y\\else n\\fi\\newenvironment{e}{}{}\\ifdefined\\e y\\else n\\fi", "yyy"),
        # a condition of the template in a branch that does not print brings its own ends; an arrow is none
        ("\\newif\\ifa\\ifa x\\ifanon y\\else z\\fi x\\else n\\fi", "n"),
        ("\\newif\\ifa\\ifa x\\ifanon{y {z}}\\else{z}\\fi x\\else n\\fi", "n"),
        ("\\newif\\ifa\\ifa $p\\iff q$\\else n\\fi $p\\iff q$", "n$p\\iff q$"),
        # which words are conditions: not one that takes arguments, one that is only named, or a macro of that name
        ("\\newif\\ifa\\atrue\\ifa y\\else n \\ifdefempty\\x{A}{B}\\fi.", "y."),
        ("\\newif\\ifa\\atrue\\ifa y\\else n \\ifblind o\\fi \\ifdefempty\\x{A}{B}\\fi.", "y."),
        ("\\newif\\ifa\\atrue\\ifa y\\else \\ifblind {A} n\\ifdefempty{\\x}{A}{B}\\fi\\fi.", "y."),
        ("\\newif\\ifa\\atrue\\ifa y\\else n\\ifdefined\\iffinal o\\fi\\fi.", "y."),
        ("\\iftrue\\iffalse\\ifdefined\\iffinal n\\fi\\fi text\\fi.", "text."),
        ("\\newif\\ifa\\ifa x\\ifblind {A} b\\else c\\fi y\\else n\\fi.", "n."),
        ("\\newif\\ifa\\atrue\\ifa y\\else \\ifblind{\\textbf{A}} n\\fi n\\fi.", "y."),
        ("\\newif\\ifa\\atrue\\ifa y\\else n\\\\\\ifblind n\\fi n\\fi.", "y."),
        ("\\newcommand{\\setup}{\\newcommand{\\ifmode}{shown}}\\setup\\ifmode.", "shown."),
        # a macro can open, divide or end a condition, as often as it is used
        ("\\newif\\ifa\\atrue\\newcommand{\\w}{\\ifa}\\iffalse\\iftoggle{x}{A}{B}\\fi\\w p\\else n\\fi. \\w q\\else n\\fi.", "p. q."),
        ("\\newif\\ifa\\atrue\\newcommand{\\w}{\\ifa}\\ifa p\\else\\ifmine{A}{B}\\fi. \\w q\\else n\\fi. \\w r\\else n\\fi.", "p. q. r."),
        ("\\newif\\ifa\\newcommand{\\w}{\\ifa n\\else}\\w p\\fi. \\ifa\\ifblind n\\else n\\fi n\\else q\\fi. \\w r\\fi.", "p. q. r."),
        ("\\newif\\ifa\\newcommand{\\e}{\\fi}\\newcommand{\\o}{\\else}\\ifa n\\else p\\ifmine{A}{B}\\e. \\atrue\\ifa q\\o n\\fi.", "p\\ifmine{A}{B}. q."),
        ("\\newif\\ifa\\atrue\\ifa y\\else n \\ifblind\\href{u}{A}\\fi\\ifmine{A}{B} n\\fi.", "y."),  # the groups belong to \\href
        ("\\newif\\ifa\\ifdefined\\a y\\else n\\fi\\ifx\\a\\undefined y\\else n\\fi\\newcommand{\\a}{}", "ny"),  # \\newif defines \\ifa, \\atrue, \\afalse
        ("\\newif\\ifa\\unless\\ifa y\\else n\\fi\\atrue\\unless\\ifa y\\else n\\fi\\unless\\ifx ab y\\fi\\unless\\ifdefined\\textbf y\\else n\\fi", "yn yn"),
        ("\\newif\\ifa\\setboolean{a}{true}\\ifa y\\else n\\fi\\setboolean{a}{false}\\ifa y\\else n\\fi", "yn"),
        ("\\newif\\ifa\\booltrue{a}\\ifa y\\else n\\fi\\boolfalse{a}\\ifa y\\else n\\fi\\newcommand{\\v}{true}\\setbool{a}{\\v}\\ifa y\\else n\\fi", "yny"),
        # what an unknown command may have run is certain again after a definition, and in real groups nothing changes
        ("\\newif\\ifa\\atrue\\foo{\\afalse}\\atrue\\ifa y\\fi", "\\foo{}y"),
        ("\\newcommand{\\a}{x}\\foo{\\renewcommand{\\a}{y}}\\renewcommand{\\a}{z}\\a", "\\foo{}z"),
        ("\\newif\\ifa\\textbf{\\atrue x}\\section{\\atrue x}{\\atrue x}\\ifa y\\else n\\fi", "\\textbf{x}\\section{x}{x}n"),
        ("\\newif\\ifa\\atrue\\newcommand{\\w}{word}\\foo{x}A long line with a \\w. {\\afalse}\\ifa y\\else n\\fi", "\\foo{x}A long line with a word. {}y"),
        ("\\renewcommand{\\empty}{v}\\newcommand{\\a}{}\\ifx\\a\\empty y\\else n\\fi", "n"),
        ("\\newcommand{\\a}{\\\\x}\\newcommand{\\b}{\\\\x }\\ifx\\a\\b y\\else n\\fi", "n"),
        # a space at the start of an argument is a token, and prints; not behind a command that takes an argument
        ("\\newcommand{\\o}[1]{\\ifx\\relax#1\\relax y\\else n\\fi}\\o{}\\o{ }\\o{x}\\o{\\textbf{x}}", "ynnn"),
        ("\\newcommand{\\a}[1]{\\LaTeX#1.}\\a{ x}\\newcommand{\\b}[1]{\\textbf#1.}\\b{ x}\\newcommand{\\c}{\\textbf}\\c x", "\\LaTeX{} x.\\textbf x.\\textbf x"),
        ("\\newcommand{\\a}[1]{\\caption#1.}\\a{ {x}}\\newcommand{\\b}[1]{$\\left#1$}\\b{ (}", "\\caption {x}.$\\left ($"),
        ("\\newcommand{\\i}[1][o]{(#1)}\\newcommand{\\a}[1]{#1\\i}\\a{x} [y]\\a{x} y\\newcommand{\\b}[1]{\\i#1}\\b{ [y]}", "x(y)x(o) y(y)"),
        # nor behind the end of a row or a rule
        ("\\newcommand{\\r}[2]{#1&#2\\tabularnewline}\\r{a}{b}\n\\midrule\n\\r{c}{d}\n", "a&b\\tabularnewline\n\\midrule\n c&d\\tabularnewline\n"),
        ("\\newcommand{\\r}{\\\\\\hline}a\\r\n\\multicolumn{2}{c}{b}", "a\\\\\\hline\\multicolumn{2}{c}{b}"),
        ("\\newcommand{\\r}[1]{#1\\\\\\addlinespace}\\r{a}\n\\multicolumn{2}{c}{b}", "a\\\\\\addlinespace\n\\multicolumn{2}{c}{b}"),
        # an argument without braces is one token
        ("\\multirow{2}*x\\multirow2{2cm}\\ours\\multirow[t]2[1]*[2pt]y", "\\multirow{2}{*}{x}\\multirow{2}{2cm}{\\ours}\\multirow[t]{2}[1]{*}[2pt]{y}"),
        ("\\newcommand{\\n}{2}\\multicolumn\\n{c}{\\multirow{\\n}*{x}}\\multicolumn{\\n}cx", "\\multicolumn{2}{c}{\\multirow{2}{*}{x}}\\multicolumn{2}{c}{x}"),
        ("\\newcommand{\\r}[1]{#1}\\newcommand{\\n}{\\r{2}}\\newcolumntype{K}{>{\\n}c}\\multicolumn\\n{K}{\\n}\\multicolumn{\\r{3}}Kx", "\\multicolumn{2}{>{2}c}{2}\\multicolumn{3}{>{2}c}{x}"),
        ("\\multicolumn{1}l{x}\\multicolumn2{c}x\\multicolumn2l\\textbf", "\\multicolumn{1}{l}{x}\\multicolumn{2}{c}{x}\\multicolumn{2}{l}{\\textbf}"),
        ("\\begin{tabular}{l*{3}c*2r>\\centering p{3cm}@\\quad>$c<$}x\\end{tabular}", "\\begin{tabular}{l*{3}{c}*{2}{r}>{\\centering} p{3cm}@{\\quad}>{$}c<{$}}x\\end{tabular}"),
        ("\\newcolumntype{t}{l}\\begin{tabular}{tS[table-format=2.1]>c}x\\end{tabular}", "\\begin{tabular}{lS[table-format=2.1]>{c}}x\\end{tabular}"),
        ("\\newcommand{\\a}[1]{\\centering#1}\\a{ \\multirow{2}{*}{x}}", "\\centering \\multirow{2}{*}{x}"),
        ("\\newcolumntype{Y}{>{\\it}l}\\newcolumntype{C}[1]{p{#1cm}}\\begin{tabular}{*{3}Y*2{Yc}C3}x\\end{tabular}", "\\begin{tabular}{*{3}{>{\\it}l}*{2}{>{\\it}lc}p{3cm}}x\\end{tabular}"),
        # environments that a macro or a macro of its end part closes
        ("\\newenvironment{e}{\\begin{a}\\begin{b}}{\\end{b}\\end{a}}\\begin{e}x\\end{e}\\bgroup y\\egroup", "\\begin{a}\\begin{b}x\\end{b}\\end{a}{y}"),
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
        ("\\ifdefined\\includegraphics y\\else n\\fi", "y", ["\\ifdefined\\includegraphics"]),  # Orange knows it, but does the template?
        ("\\ifdefined\\foo y\\else n\\fi\\renewcommand{\\foo}{}", "n", ["\\ifdefined\\foo"]),  # there was one before
        ("\\ifdefined\\foo y\\else\\newcommand{\\foo}{n}\\foo\\fi", "n", ["\\ifdefined\\foo"]),  # perhaps there was one
        ("\\newif\\ifa\\newcommand{\\w}{\\ifa}\\ifdefined\\foo n\\else y\\fi\\w\\newcommand{\\foo}{x}\\fi.", "y.", ["\\ifdefined\\foo"]),
        ("\\ifx\\foo\\undefined y\\else n\\fi", "y", ["\\ifx\\foo"]),
        ("\\ifx\\foo\\bar y\\else n\\fi", "y\\else n\\fi", ["\\ifx"]),
        ("\\ifx\\\\\\tabularnewline y\\else n\\fi", "y\\else n\\fi", ["\\ifx"]),  # the same in a table only
        ("\\ifx^\\sp y\\else n\\fi", "y\\else n\\fi", ["\\ifx"]),
        ("\\newif\\ifa\\setboolean{a}{\\blind}\\ifa y\\else n\\fi", "\\setboolean{a}{\\blind}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\unless\\ifblind y\\else n\\fi", "\\ifblind y\\else n\\fi", ["\\ifblind"]),
        ("\\newif\\ifa\\atrue\\ifa y\\else n", "y\\else n", ["\\ifa"]),
        # whether an unknown command runs what is in its arguments nobody can tell
        ("\\newif\\ifa\\ifthenelse{\\equal{x}{x}}{\\atrue}{}\\ifa y\\else n\\fi", "\\ifthenelse{\\equal{x}{x}}{}{}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\\\foo{\\atrue}\\ifa y\\else n\\fi", "\\\\foo{}n", []),
        ("\\newif\\ifa\\foo*[o]{\\baz{\\atrue}}\\ifa y\\else n\\fi", "\\foo*[o]{\\baz{}}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\foo{\\newcommand{\\a}{1}}\\ifdefined\\a y\\else n\\fi", "\\foo{}\\ifdefined\\a y\\else n\\fi", ["\\ifdefined"]),
        ("\\foo{\\newcommand{\\a}{1}}\\ifx\\a\\undefined y\\else n\\fi", "\\foo{}y\\else n\\fi", ["\\ifx"]),
        ("\\ifdefined\\a y\\else n\\fi\\foo{\\newcommand{\\a}{1}}", "n\\foo{}", ["\\ifdefined\\a"]),
        ("\\newcommand{\\a}{Alice}\\foo{\\renewcommand{\\a}{Bob}}\\a", "\\foo{}Alice", ["\\a"]),
        ("\\ifanon x\\else y\\fi", "\\ifanon x\\else y\\fi", ["\\ifanon"]),
        ("\\newcommand{\\w}{\\ifblind}\\w x\\else y\\fi\n\\w x\\else y\\fi", "\\ifblind x\\else y\\fi\n\\ifblind x\\else y\\fi", ["\\ifblind", "\\ifblind"]),
        ("\\newif\\ifa\\ifa n\\ifblind{A}{B}\\fi n\\else y\\fi.", "y.", ["\\ifblind"]),  # or does it take two texts, and the \\fi is that of \\ifa?
        # what a branch that is gone, or one more branch, leaves over
        ("\\newif\\ifa\\newcommand{\\e}{\\fi}\\ifa\\begin{b}n\\else y\\e\\end{b}\\ifa{n\\else y\\fi}z", "yyz", ["\\end{b}", "}"]),
        ("\\ifblind\\begin{a}\\else\\begin{b}\\fi x\\end{a}", "\\ifblind\\begin{a}\\else\\begin{b}\\fi x\\end{b}\\end{a}", ["\\ifblind", "\\begin{b}"]),
        ("\\newcommand{\\n}[1]{\\ref{#1}}a \\n\n\nb", "a \\texttt{\\textbackslash{}n}\n\nb", ["\\n"]),
        ("\\NewDocumentCommand{\\j}{s m}{\\ref{#2}}\\j{b}.", "\\NewDocumentCommand{\\j}{s m}{\\ref{#2}}\\j{b}.", ["\\j"]),
        ("\\newcommand{\\x}{\\label{a}\\x\\x\\x}\\x", "\\texttt{\\textbackslash{}x}", ["\\x"]),
        ("\\ifnum1>0 a\\else b\\fi c", "\\ifnum1>0 a\\else b\\fi c", ["\\ifnum"]),
        ("\\newif\\ifa\\ifnum1>0 \\atrue\\fi\\ifa x\\else y\\fi", "\\ifnum1>0 \\fi\\ifa x\\else y\\fi", ["\\ifnum", "\\ifa"]),
    ],
)
def test_what_cannot_be_expanded_is_reported_and_stays_visible(text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text)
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
