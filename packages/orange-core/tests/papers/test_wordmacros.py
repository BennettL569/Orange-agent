r"""The one pass over the macros of a paper (``papers/wordmacros.py``): what TeX would leave of the text."""

from __future__ import annotations

import time

import pytest
from orange_core.papers.wordmacros import expand, read_main
from orange_core.papers.wordscan import PRIVATE, Store, normalised

HANDLED = frozenset("ref label caption begin end includegraphics hspace multicolumn section relax".split())


def expanded(text: str, main: str = "", files: dict[str, str] | None = None) -> tuple[str, list[int | None], list[str]]:
    store = Store()
    reported: list[str] = []
    out = expand(normalised(text, "f", store), HANDLED, lambda token, _place, _code: reported.append(token), read_main(main, store, files))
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
        *((f"{command}\n\\newif\\ifan\n\\antrue\n\\ifan 1\\else 2\\fi", f"{command}\n1") for command in (
            "\\newlength{\\x}", "\\newlength\\x", "\\newsavebox{\\x}", "\\allowdisplaybreaks", "\\allowdisplaybreaks[4]", "\\onecolumn", "\\normalfont", "\\null", "\\FloatBarrier",
        )),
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
        ("\\ifthenelse{\\equal{\\empty}{}}{y}{n}\\IfStrEq{\\empty x}{x}{y}{n}\\ifstrequal{\\empty}{}{y}{n}", "yyn"),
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
        # \\expandafter: what it stands before waits until the next command is expanded; \\else and \\fi are no argument
        ("\\newcommand{\\m}{anon}\\expandafter\\ifstrequal\\expandafter{\\m}{anon}{y}{n}", "y"),
        ("\\newcommand{\\m}{}\\expandafter\\ifblank\\expandafter{\\m}{y}{n}\\expandafter\\ifstrempty\\expandafter{\\m}{y}{n}\\expandafter\\IfBlankTF\\expandafter{\\m}{y}{n}", "yyy"),
        ("\\newcommand{\\n}{\\empty}\\expandafter\\ifdefempty\\n{y}{n}\\expandafter\\ifx\\n\\empty y\\else n\\fi", "yy"),
        ("\\newif\\ifa\\newcommand{\\v}{true}\\expandafter\\setbool\\expandafter{a}{\\v}\\ifa y\\else n\\fi", "y"),
        ("\\newif\\ifa\\newcommand{\\f}[2]{#1}\\newcommand{\\s}[2]{#2}\\atrue\\ifa\\expandafter\\f\\else\\expandafter\\s\\fi{y}{n}\\afalse\\ifa\\expandafter\\f\\else\\expandafter\\s\\fi{n}{y}", "yy"),
        ("\\newif\\ifa\\newcommand{\\g}[1]{}\\newcommand{\\hide}{\\ifa\\expandafter\\g\\fi}\\atrue\\hide{n}y\\afalse\\hide{y}", "y{y}"),
        ("\\newcommand{\\a}{x}\\newcommand{\\b}{y}\\expandafter\\expandafter\\expandafter\\a\\expandafter\\b\\b", "xyy"),
        ("\\expandafter\\ifblank\\expandafter{\\empty}{y}{n}a\\empty{} b\\renewcommand{\\empty}{c}\\empty", "ya{} bc"),
        ("\\expandafter\\textbf\\expandafter{\\foo} \\expandafter\\foo\\bar", "\\textbf{\\foo} \\foo\\bar"),
        # in a branch that is passed over a condition counts also where it is only named
        ("\\newif\\ifa\\newif\\ifb\\ifa\\ifdefined\\ifb n\\else n\\fi n\\fi n\\fi y", "y"),
        ("\\newif\\ifa\\newif\\ifb\\iffalse\\ifx\\ifa\\ifb n\\fi n\\fi n\\fi n\\fi y", "y"),
        ("\\newif\\ifa\\newif\\ifb\\atrue\\ifa y\\else\\ifdefined\\ifb n\\else n\\fi n\\fi n\\fi y", "yy"),
        ("\\newif\\ifa\\newif\\ifb\\atrue\\ifa\\ifdefined\\ifb y\\else n\\fi y\\else n\\fi y", "yyy"),
        # a word that is text is no name of a switch
        ("\\newbool{a}\\booltrue{a}\\textbf{a}\\foo{a word}\\ref{a}\\ifa y\\else n\\fi", "\\textbf{a}\\foo{a word}\\ref{a}y"),
        # how long a setting holds: an interval opens no [..], and an environment begun by its command is no group
        ("\\newif\\ifa For $x\\in[0,1)$ and $\\left[0,1\\right)$ we {\\bf see} [a \\atrue\\ifa y\\else n\\fi", " For $x\\in[0,1)$ and $\\left[0,1\\right)$ we {\\bf see} [a y"),
        ("\\newif\\ifa\\atrue\\textcolor{red}{\\afalse a}\\centerline{\\afalse b}\\ifa y\\else n\\fi", "\\textcolor{red}{a}\\centerline{b}y"),
        ("\\newif\\ifa\\atrue\\center\\afalse x\\endcenter\\ifa n\\else y\\fi\\itemize\\atrue\\item x\\enditemize\\ifa y\\else n\\fi", "\\begin{center} x\\end{center}y\\begin{itemize}\\item x\\end{itemize}y"),
        ("\\newif\\ifa\\atrue\\begin{tabular}{l}\\makecell{\\afalse x\\\\\\ifa y\\else n\\fi}\\shortstack{\\afalse x\\\\\\ifa y\\else n\\fi}\\end{tabular}", "\\begin{tabular}{l}\\makecell{x\\\\y}\\shortstack{x\\\\y}\\end{tabular}"),
        ("\\newif\\ifa\\atrue\\begin{longtable}{l}\\afalse\\endhead\\ifa y\\else n\\fi\\end{longtable}", "\\begin{longtable}{l}\\endhead y\\end{longtable}"),
        ("\\newif\\ifa\\newcommand{\\long}{\\atrue\\ifa y\\else n\\fi and more words}\\begin{tabular}{l}\\long\\end{tabular}", "\\begin{tabular}{l}yand more words\\end{tabular}"),
        ("\\newif\\ifa\\begin{tabular}{ll}\\atrue x\\\\\\ifa n\\else y\\fi&\\centering\\atrue z\\tabularnewline\\ifa n\\else y\\fi\\end{tabular}", "\\begin{tabular}{ll}x\\\\y&\\centering z\\tabularnewline y\\end{tabular}"),
        # a body without braces is one token, and the setter in it is not carried out
        ("\\newif\\ifa\\newcommand\\b\\atrue\\ifa n\\else y\\fi\\b\\ifa y\\else n\\fi", "yy"),
        # a command of LaTeX changes no macro and keeps no setter; whether a macro is defined is certain behind any command that only gets it
        ("\\newcommand{\\w}{}\\textbf{\\w}\\section{\\w}\\ifdefempty{\\w}{y}{n}", "\\textbf{}\\section{}y"),
        ("\\newcommand{\\w}{R}$x\\in\\w$\\ifdefined\\w y\\else n\\fi", "$x\\in R$y"),
        ("\\newif\\ifa\\global\\atrue\\ifa y\\else n\\fi", "\\global y"),
        # the form of a number
        ("\\newif\\ifa\\atrue\\renewcommand{\\thefigure}{\\ifa y\\else n\\fi\\arabic{figure}}\\newtoggle{b}\\renewcommand{\\labelenumi}{\\iftoggle{b}{n}{y}}", "\\renewcommand{\\thefigure}{y\\arabic{figure}}\\renewcommand{\\labelenumi}{y}"),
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
        ("\\newif\\ifa\\atrue\\ifnum1>0 \\newif\\ifa\\fi\\ifa x\\else y\\fi", "\\ifnum1>0 \\fi\\ifa x\\else y\\fi", ["\\ifnum", "\\ifa"]),  # is it false again?
        ("\\ifnum1>0 \\newif\\ifb\\fi\\ifdefined\\ifb x\\else y\\fi", "\\ifnum1>0 \\fi\\ifdefined\\ifb x\\else y\\fi", ["\\ifnum", "\\ifdefined"]),
        # set where Orange does not follow how long that holds
        ("\\newif\\ifa$\\atrue z$\\ifa x\\else y\\fi", "$z$\\ifa x\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa{\\[z \\setboolean{a}{true}\\]}\\ifa x\\else y\\fi", "{\\[z \\]}y", []),
        ("\\newif\\ifa$z$ \\atrue\\ifa x\\else y\\fi", "$z$ x", []),
        ("\\newif\\ifa\\begin{itemize}[before=\\atrue]\\item \\ifa x\\else y\\fi\\end{itemize}\\ifa x\\else y\\fi",
         "\\begin{itemize}[before=]\\item \\ifa x\\else y\\fi\\end{itemize}y", ["\\ifa"]),
        ("\\newif\\ifa\\newcommand{\\on}{\\atrue}\\begin{tabular}{l>{\\on}l}b&\\ifa x\\else y\\fi\\\\\\ifa x\\else y\\fi\\end{tabular}\\ifa x\\else y\\fi",
         "\\begin{tabular}{l>{}l}b&\\ifa x\\else y\\fi\\\\\\ifa x\\else y\\fi\\end{tabular}y", ["\\ifa", "\\ifa"]),
        ("\\newif\\ifa\\begin{tabular}{ll}\\multicolumn{1}{>{\\atrue}l}{\\ifa x\\else y\\fi}&\\ifa x\\else y\\fi\\end{tabular}",
         "\\begin{tabular}{ll}\\multicolumn{1}{>{}l}{\\ifa x\\else y\\fi}&y\\end{tabular}", ["\\ifa"]),
        ("\\newif\\ifa\\begin{list}{}{\\atrue}\\item \\ifa x\\else y\\fi\\end{list}\\begin{center}{\\atrue\\ifa x\\fi}\\ifa x\\else y\\fi\\end{center}",
         "\\begin{list}{}{}\\item \\ifa x\\else y\\fi\\end{list}\\begin{center}{x}y\\end{center}", ["\\ifa"]),
        ("\\iftrue x\\ifdef\\ifdraft{a}{b}y\\else z\\fi.", "xby.", ["\\ifdef\\ifdraft"]),  # the name after it opens nothing
        ("\\ifdefined\\includegraphics y\\else n\\fi", "y", ["\\ifdefined\\includegraphics"]),  # Orange knows it, but does the template?
        ("\\ifdefined\\foo y\\else n\\fi\\renewcommand{\\foo}{}", "n", ["\\ifdefined\\foo"]),  # there was one before
        ("\\ifdefined\\foo y\\else\\newcommand{\\foo}{n}\\foo\\fi", "n", ["\\ifdefined\\foo"]),  # perhaps there was one
        ("\\newif\\ifa\\newcommand{\\w}{\\ifa}\\ifdefined\\foo n\\else y\\fi\\w\\newcommand{\\foo}{x}\\fi.", "y.", ["\\ifdefined\\foo"]),
        ("\\ifx\\foo\\undefined y\\else n\\fi", "y", ["\\ifx\\foo"]),
        ("\\ifx\\foo\\bar y\\else n\\fi", "\\ifx\\foo\\bar y\\else n\\fi", ["\\ifx"]),
        ("\\ifx\\\\\\tabularnewline y\\else n\\fi", "\\ifx\\\\\\tabularnewline y\\else n\\fi", ["\\ifx"]),  # the same in a table only
        ("\\ifx^\\sp y\\else n\\fi", "\\ifx^\\sp y\\else n\\fi", ["\\ifx"]),
        ("\\newif\\ifa\\setboolean{a}{\\blind}\\ifa y\\else n\\fi", "\\setboolean{a}{\\blind}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\unless\\ifblind y\\else n\\fi", "\\ifblind y\\else n\\fi", ["\\ifblind"]),
        ("\\newif\\ifa\\atrue\\ifa y\\else n", "y\\else n", ["\\ifa"]),
        ("\\newif\\ifa\\newcommand{\\e}{\\fi}\\newcommand{\\o}{\\else}\\ifa n\\else p\\ifmine{A}{B}\\e. \\atrue\\ifa q\\o n\\fi.", "p\\ifmine A\\else B\\fi. q.", ["\\ifmine"]),  # it takes its texts as arguments
        # whether an unknown command runs what is in its arguments nobody can tell
        ("\\newif\\ifa\\ifthenelse{\\equal{x}{x}}{\\atrue}{}\\ifa y\\else n\\fi", "y", []),
        ("\\newif\\ifa\\ifthenelse{\\value{page}=1}{\\atrue}{}\\ifa y\\else n\\fi", "\\ifthenelse\\else\\fi\\ifa y\\else n\\fi", ["\\ifthenelse", "\\ifa"]),
        ("\\newif\\ifa\\\\foo{\\atrue}\\ifa y\\else n\\fi", "\\\\foo{}n", []),
        ("\\newif\\ifa\\foo*[o]{\\baz{\\atrue}}\\ifa y\\else n\\fi", "\\foo*[o]{\\baz{}}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\foo{\\newcommand{\\a}{1}}\\ifdefined\\a y\\else n\\fi", "\\foo{}\\ifdefined\\a y\\else n\\fi", ["\\ifdefined"]),
        ("\\foo{\\newcommand{\\a}{1}}\\ifx\\a\\undefined y\\else n\\fi", "\\foo{}\\ifx\\a\\undefined y\\else n\\fi", ["\\ifx"]),
        ("\\ifdefined\\a y\\else n\\fi\\foo{\\newcommand{\\a}{1}}", "n\\foo{}", ["\\ifdefined\\a"]),
        ("\\newcommand{\\a}{Alice}\\foo{\\renewcommand{\\a}{Bob}}\\a", "\\foo{}Alice", ["\\a"]),
        ("\\ifanon x\\else y\\fi", "\\ifanon x\\else y\\fi", ["\\ifanon"]),
        ("\\newcommand{\\w}{\\ifblind}\\w x\\else y\\fi\n\\w x\\else y\\fi", "\\ifblind x\\else y\\fi\n\\ifblind x\\else y\\fi", ["\\ifblind", "\\ifblind"]),
        ("\\newif\\ifa\\ifa n\\ifblind{A}{B}\\fi n\\else y\\fi.", "y.", ["\\ifblind"]),  # or does it take two texts, and the \\fi is that of \\ifa?
        ("\\newcommand{\\f}[2]{#1}\\newcommand{\\s}[2]{#2}\\ifnum1>0 \\expandafter\\f\\else\\expandafter\\s\\fi{a}{b}", "\\ifnum1>0 \\texttt{\\textbackslash{}f}\\else\\texttt{\\textbackslash{}s}\\fi{a}{b}", ["\\ifnum", "\\f", "\\s"]),
        ("\\newif\\ifa\\renewcommand{\\thefigure}{\\ifa y\\else n\\fi}\\atrue", "\\renewcommand{\\thefigure}{\\ifa y\\else n\\fi}", ["\\ifa"]),
        ("\\newif\\ifa\\atrue\\begin{tabular}{l\\ifa l\\fi m{1cm}\\ifpdf l\\fi}\\end{tabular}", "\\begin{tabular}{llm{1cm}\\ifpdf l\\fi}\\end{tabular}", ["\\ifpdf"]),
        ("$\\newcommand{\\w}{1}\\w$\\ifdefined\\w y\\else n\\fi", "$1$\\ifdefined\\w y\\else n\\fi", ["\\w", "\\ifdefined"]),
        ("\\newcommand{\\w}{a}$\\renewcommand{\\w}{b}\\w$ \\w", "$b$ b", ["\\w"]),
        ("\\newcommand{\\w}{a}\\begin{theorem}[\\renewcommand{\\w}{b}\\w]\\w\\end{theorem}\\w", "\\begin{theorem}[b]b\\end{theorem}a", ["\\w"]),
        ("\\newcommand{\\w}{a}\\begin{list}{}{\\renewcommand{\\w}{b}}\\item \\w\\end{list}\\w", "\\begin{list}{}{}\\item b\\end{list}a", ["\\w"]),
        ("\\newcommand{\\w}{a}\\texorpdfstring{\\renewcommand{\\w}{b}}{}\\w", "\\texorpdfstring{}{}a", ["\\w"]),
        ("\\newif\\ifa\\ifnum1>0 \\begin{small}\\fi\\atrue a\\ifnum1>0 \\end{small}\\fi\\ifa y\\else n\\fi", "\\ifnum1>0 \\begin{small}\\fi a\\ifnum1>0 \\end{small}\\fi\\ifa y\\else n\\fi", ["\\ifnum", "\\ifnum", "\\ifa"]),
        ("\\newif\\ifa\\ifthenelse{\\value{page}>9}{\\begin{small}}{}\\atrue a\\ifthenelse{\\value{page}>9}{\\end{small}}{}\\ifa y\\else n\\fi", "\\ifthenelse\\begin{small}\\else\\fi a\\ifthenelse\\end{small}\\else\\fi\\ifa y\\else n\\fi", ["\\ifthenelse", "\\ifthenelse", "\\ifa"]),
        ("\\newcommand{\\w}{a}\\ifnum1>0 \\begingroup\\fi\\renewcommand{\\w}{b}\\ifnum1>0 \\endgroup\\fi\\w", "\\ifnum1>0 {\\fi\\ifnum1>0 }\\fi a", ["\\ifnum", "\\ifnum", "\\w"]),
        # \\expandafter before a macro that is no mere text, or may have been changed: LaTeX compares what Orange does not know
        ("\\DeclareRobustCommand{\\n}{}\\expandafter\\ifblank\\expandafter{\\n}{b}{c}", "\\ifblank b\\else c\\fi", ["\\ifblank"]),
        ("\\newcommand{\\n}[1][x]{}\\expandafter\\ifblank\\expandafter{\\n}{b}{c}", "\\ifblank b\\else c\\fi", ["\\ifblank"]),
        ("\\NewDocumentCommand{\\n}{}{}\\expandafter\\ifstrempty\\expandafter{\\n}{b}{c}", "\\ifstrempty b\\else c\\fi", ["\\ifstrempty"]),
        ("\\expandafter\\ifstrequal\\expandafter{\\jobname}{x}{b}{c}", "\\ifstrequal b\\else c\\fi", ["\\ifstrequal"]),
        ("\\newcommand{\\n}{a}\\ifnum1>0 \\renewcommand{\\n}{x}\\fi\\expandafter\\ifstrequal\\expandafter{\\n}{a}{b}{c}", "\\ifnum1>0 \\fi\\ifstrequal b\\else c\\fi", ["\\ifnum", "\\ifstrequal"]),
        # so does a test on such a macro
        ("\\newcommand{\\n}{a}\\ifcls\\renewcommand{\\n}{x}\\fi\\ifthenelse{\\equal{\\n}{x}}{b}{c}\\IfStrEq{\\n}{x}{b}{c}", "\\ifcls\\fi\\ifthenelse b\\else c\\fi\\IfStrEq b\\else c\\fi", ["\\ifcls", "\\ifthenelse", "\\IfStrEq"]),
        ("\\newcommand{\\n}{a}$\\renewcommand{\\n}{x}$\\ifthenelse{\\equal{\\n}{x}}{b}{c}", "${}$\\ifthenelse b\\else c\\fi", ["\\ifthenelse"]),
        ("\\newbool{a}\\newcommand{\\v}{true}\\ifcls\\renewcommand{\\v}{false}\\fi\\setbool{a}{\\v}\\ifa b\\else c\\fi", "\\ifcls\\fi\\setbool{a}{false}\\ifa b\\else c\\fi", ["\\ifcls", "\\v", "\\ifa"]),
        ("\\newbool{a}\\newbool{x}\\newcommand{\\n}{a}\\ifcls\\renewcommand{\\n}{x}\\fi\\ifbool{\\n}{b}{c}", "\\ifcls\\fi\\ifbool b\\else c\\fi", ["\\ifcls", "\\ifbool"]),
        # a command Orange does not know gets the name of a switch
        ("\\newbool{a}\\forcsvlist{\\foo}{a,x}\\ifa b\\else c\\fi", "\\forcsvlist{\\foo}{a,x}\\ifa b\\else c\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\pgfkeys{/v/a=true}\\ifa b\\else c\\fi", "\\pgfkeys{/v/a=true}\\ifa b\\else c\\fi", ["\\ifa"]),
        # a formula in the text of another one
        ("\\newif\\ifa$x=\\text{$\\atrue z$ \\ifa b\\else c\\fi}$", "$x=\\text{$z$ \\ifa b\\else c\\fi}$", ["\\ifa"]),
        # an environment that is not expanded shows its text, whatever its conditions say
        ("\\newif\\ifa\\atrue\\NewDocumentEnvironment{h}{+b}{\\ifa\\else#1\\fi}{}\\begin{h}n\\end{h}", "\\begin{h}n\\end{h}", ["h", "\\ifa"]),
        # a \\\\ behind \\centering may end a line of its cell only
        ("\\newif\\ifa\\begin{tabular}{>{\\raggedright}p{3cm}l}\\atrue x\\\\\\ifa y\\else n\\fi&\\ifa n\\else y\\fi\\tabularnewline\\end{tabular}\\ifa n\\else y\\fi",
         "\\begin{tabular}{>{\\raggedright}p{3cm}l}x\\\\\\ifa y\\else n\\fi&\\ifa n\\else y\\fi\\tabularnewline\\end{tabular}y", ["\\ifa", "\\ifa"]),
        ("\\newif\\ifa\\begin{tabular}{l}\\centering\\atrue x\\\\\\ifa y\\else n\\fi\\end{tabular}", "\\begin{tabular}{l}\\centering x\\\\\\ifa y\\else n\\fi\\end{tabular}", ["\\ifa"]),
        # what a branch that is gone, or one more branch, leaves over
        ("\\newif\\ifa\\newcommand{\\e}{\\fi}\\ifa\\begin{b}n\\else y\\e\\end{b}\\ifa{n\\else y\\fi}z", "yyz", ["\\end{b}", "}"]),
        ("\\ifblind\\begin{a}\\else\\begin{b}\\fi x\\end{a}", "\\ifblind\\begin{a}\\else\\end{a}\\begin{b}\\fi x", ["\\ifblind", "\\begin{a}", "\\end{a}"]),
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
        ("{\\ifnum1>0 \\begin{x}\\fi b}\\bgroup\\ifnum1>0 \\begin{x}\\fi b\\egroup c", "{\\ifnum1>0 \\begin{x}\\fi b\\end{x}}{\\ifnum1>0 \\begin{x}\\fi b\\end{x}}c", ["\\ifnum", "\\begin{x}", "\\ifnum", "\\begin{x}"]),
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
        # a command that Orange does not know may change a macro that it gets, or that the body of a macro not expanded changes: no test of its text is decided behind it
        ("\\newcommand{\\w}{}\\appto\\w{x}\\ifdefempty{\\w}{n}{y}", "\\appto{x}\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\newcommand{\\w}{}{\\gappto\\w{x}}\\ifdefempty{\\w}{n}{y}", "{\\gappto{x}}\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\newcommand{\\w}{}\\patchcmd{\\w}{a}{b}{}{}\\ifx\\w\\empty n\\else y\\fi", "\\patchcmd{}{a}{b}{}{}\\ifx\\w\\empty n\\else y\\fi", ["\\ifx"]),
        ("\\newcommand{\\w}{}\\csappto{w}{x}\\ifdefempty{\\w}{n}{y}", "\\csappto{w}{x}\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\newcommand{\\w}{}\\undef\\w\\ifdef{\\w}{n}{y}", "\\undef\\ifdef n\\else y\\fi", ["\\ifdef"]),
        ("\\newcommand{\\w}{}\\StrLeft{abc}{1}[\\w]\\ifthenelse{\\equal{\\w}{a}}{y}{n}", "\\StrLeft{abc}{1}[]\\ifthenelse y\\else n\\fi", ["\\ifthenelse"]),
        ("\\newcommand{\\w}{0}\\pgfmathsetmacro{\\w}{1+1}\\ifthenelse{\\equal{\\w}{2}}{y}{n}", "\\pgfmathsetmacro{0}{1+1}\\ifthenelse y\\else n\\fi", ["\\ifthenelse"]),
        ("\\newcommand{\\w}{}\\newcommand{\\b}[1]{\\gappto\\w{#1}}\\forcsvlist{\\b}{x}\\ifdefempty{\\w}{n}{y}", "\\forcsvlist{\\texttt{\\textbackslash{}b}}{x}\\ifdefempty n\\else y\\fi", ["\\b", "\\ifdefempty"]),
        ("\\newcommand{\\w}{}\\newcommand{\\v}{}\\StrCut{a-b}{-}\\w\\v\\ifdefempty{\\w}{n}{y}\\ifdefempty{\\v}{n}{y}", "\\StrCut{a-b}{-}\\ifdefempty n\\else y\\fi\\ifdefempty n\\else y\\fi", ["\\ifdefempty", "\\ifdefempty"]),
        ("\\newcommand{\\w}{}\\pgfkeysgetvalue{/v/a}\\w\\ifdefempty{\\w}{n}{y}", "\\pgfkeysgetvalue{/v/a}\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        # \\docsvlist runs \\do
        ("\\newcommand{\\w}{}\\renewcommand{\\do}[1]{\\renewcommand{\\w}{#1}}\\docsvlist{b}\\ifdefempty{\\w}{n}{y}", "\\docsvlist{b}\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\newif\\ifa\\newcommand{\\l}{}\\renewcommand{\\do}[1]{\\atrue}\\afalse\\dolistloop\\l\\ifa y\\else n\\fi", "\\dolistloop\\ifa y\\else n\\fi", ["\\ifa"]),
        # the same for a switch: a setter that such a command gets, or that is redefined
        ("\\newif\\ifa{\\aftergroup\\atrue}\\ifa y\\else n\\fi", "{\\aftergroup}\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\renewcommand{\\atrue}{}\\atrue\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\renewcommand{\\ifa}{\\iftrue}\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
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
        # turned round, and names that the main file defines or may define
        ("\\newif\\ifanon\\anontrue", "\\unless\\ifanon A Name\\else Anonymous\\fi", "Anonymous", []),
        ("\\newif\\ifanon\\unless\\iffalse\\anontrue\\fi", "\\ifanon a\\else b\\fi", "a", []),
        ("\\newif\\ifanon\\ifdraft\\anontrue\\fi", "\\unless\\ifanon{Alice}\\fi", "\\ifanon{Alice}\\fi", ["\\ifanon"]),
        ("\\newif\\ifanon\\IfFileExists{x}{\\anontrue}{}", "\\ifanon a\\else b\\fi", "\\ifanon a\\else b\\fi", ["\\ifanon"]),
        ("\\newcommand{\\own}{x}", "\\ifdef{\\own}{a}{b}\\ifundef\\own{a}{b}\\ifdefined\\own a\\else b\\fi\\unless\\ifdefined\\own a\\else b\\fi\\ifx\\own\\undefined a\\else b\\fi", "ababb", []),
        ("\\ifnum1=2\\newcommand{\\own}{x}\\fi", "\\ifdef{\\own}{a}{b}\\unless\\ifdefined\\own a\\else b\\fi\\ifx\\own\\undefined a\\else b\\fi", "\\ifdef a\\else b\\fi\\ifdefined\\own a\\else b\\fi\\ifx\\own\\undefined a\\else b\\fi", ["\\ifdef", "\\ifdefined", "\\ifx"]),
        ("\\newcommand{\\ifmine}[2]{#1}", "\\ifmine{A}{B}\\ifx\\ifmine\\empty a\\else b\\fi", "\\ifmine{A}{B}\\ifx\\ifmine\\empty a\\else b\\fi", ["\\ifx"]),
    ],
    ids=["boolean", "newif", "toggle and macro", "hook and later", "condition", "macro in a condition", "unknown name", "known name", "behind a section", "behind the first file", "macro in a hook", "hook", "hook with True", "hook in the document", "the hooks in their order", "hook not taken",
         "unless", "unless in the main file", "unless and not known", "in the argument of a command", "a name of the main file", "a name it may define", "its macro is no condition"],
)
def test_switches_of_the_main_file_hold_in_the_sections(main: str, text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text, main)
    assert (found, reported) == (result, tokens)


@pytest.mark.parametrize(
    ("main", "text", "result", "tokens"),
    [
        # something says otherwise in a way that is not followed
        ("\\newif\\ifa\\let\\ifa\\iftrue", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\newif\\ifb\\btrue\\let\\ifa\\ifb", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\csname atrue\\endcsname", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\def\\setit#1{\\csname a#1\\endcsname}\\setit{true}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newbool{a}\\newcommand{\\v}{false}\\def\\v{true}\\setbool{a}{\\v}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\AddToHook{begindocument/end}{\\csname atrue\\endcsname}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\newcommand{\\mode}[1]{\\setboolean{a}{#1}}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\newcommand{\\mode}[1]{\\csname a#1\\endcsname}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newbool{a}\\def\\s{\\setbool{a}}\\s{true}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifab\\newcommand{\\p}{a}\\csname\\p btrue\\endcsname", "\\ifab y\\else n\\fi", "\\ifab y\\else n\\fi", ["\\ifab"]),
        ("\\newif\\ifa\\pgfkeys{/v/a/.is if=a}\\pgfkeys{/v/a=true}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newtoggle{a}\\csname toggletrue\\endcsname{a}", "\\iftoggle{a}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        ("\\newtoggle{a}\\newcommand{\\s}[1]{\\csuse{toggle#1}{a}}\\s{true}", "\\iftoggle{a}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        # it names the setter and does not run it, or makes it another command
        ("\\newif\\ifa\\let\\b\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\let\\b=\\atrue", "\\unless\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\global\\let\\b\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\AtBeginDocument{\\let\\b\\atrue}", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\newcommand\\b\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\providecommand\\b\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\NewCommandCopy\\b\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\renewcommand{\\atrue}{}\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\let\\atrue\\relax\\atrue", "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        # other spellings
        ("\\newif\\ifa\\cslet{ifa}{\\iftrue}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\letcs{\\ifa}{iftrue}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\csletcs{ifa}{iftrue}", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newif\\ifa\\cs_set_eq:NN\\ifa\\iftrue", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        ("\\newtoggle{a2}\\csname toggletrue\\endcsname{a2}", "\\iftoggle{a2}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        ("\\newbool{a2}\\pgfkeys{/v/a/.is if=a2}\\pgfkeys{/v/a=true}", "\\ifbool{a2}{y}{n}", "\\ifbool y\\else n\\fi", ["\\ifbool"]),
        # these only look like one of them
        ("\\newif\\ifa\\makeatletter\n\\atrue\n\\makeatother\\sloppy\\global\\atrue", "\\ifa y\\else n\\fi", "y", []),
        # a word there that is no name of a switch
        ("\\documentclass[a]{b}\\newif\\ifa\\atrue\\pagestyle{a}\\bibliography{a}", "\\ifa y\\else n\\fi", "y", []),
        # a macro of it that a section uses
        ("\\newbool{a}\\newcommand{\\s}{\\booltrue{a}}", "\\boolfalse{a}\\s\\ifa y\\else n\\fi", "\\s\\ifa y\\else n\\fi", ["\\ifa"]),
        # one that may define a macro of the section anew, also through another or as an environment; not what it only defines before
        ("\\newcommand{\\b}{\\renewcommand{\\w}{x}}", "\\newcommand{\\w}{}\\b\\ifdefempty{\\w}{n}{y}", "\\b\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\newcommand{\\b}{\\renewcommand{\\w}{x}}\\newcommand{\\c}{\\b}", "\\newcommand{\\w}{}\\c\\ifdefempty{\\w}{n}{y}", "\\c\\ifdefempty n\\else y\\fi", ["\\ifdefempty"]),
        ("\\def\\b{\\renewcommand{\\w}{x}}", "\\newcommand{\\w}{}\\b\\ifx\\w\\empty n\\else y\\fi", "\\b\\ifx\\w\\empty n\\else y\\fi", ["\\ifx"]),
        ("\\newenvironment{e}{\\renewcommand{\\w}{x}}{}", "\\newcommand{\\w}{}\\begin{e}\\ifdefempty{\\w}{n}{y}\\end{e}", "\\begin{e}\\ifdefempty n\\else y\\fi\\end{e}", ["\\ifdefempty"]),
        ("\\newcommand{\\w}{}\\author{\\w}", "\\renewcommand{\\w}{x}\\ifdefempty{\\w}{n}{y}", "y", []),
        ("\\newcommand{\\s}{a}", "\\newbool{a}\\newbool{b}\\booltrue{\\s}\\ifa y\\else n\\fi\\ifbool{\\s}{y}{n}\\ifb y\\else n\\fi", "\\booltrue{\\s}\\ifa y\\else n\\fi\\ifbool y\\else n\\fi\\ifb y\\else n\\fi", ["\\ifa", "\\ifbool", "\\ifb"]),
        ("\\newcommand{\\m}{x}", "\\expandafter\\ifstrequal\\expandafter{\\m}{x}{y}{n}", "\\ifstrequal y\\else n\\fi", ["\\ifstrequal"]),
        ("\\def\\m{x}", "\\expandafter\\ifstrequal\\expandafter{\\m}{x}{y}{n}", "\\ifstrequal y\\else n\\fi", ["\\ifstrequal"]),
        ("\\newcommand{\\m}{}", "\\newcommand{\\c}[1]{\\expandafter\\ifblank\\expandafter{#1}{y}{n}}\\c{\\m}", "\\ifblank y\\else n\\fi", ["\\ifblank"]),
        ("\\def\\m{x}\\let\\n\\relax", "\\ifdef{\\m}{y}{n}\\ifdefined\\n y\\else n\\fi", "\\ifdef y\\else n\\fi\\ifdefined\\n y\\else n\\fi", ["\\ifdef", "\\ifdefined"]),
        # between two sections
        ("\\newif\\ifa\\begin{document}\\input{s1}\\atrue\\input{s2}\\end{document}", "\\afalse\\ifa y\\else n\\fi\\atrue\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi y", ["\\ifa"]),
        ("\\begin{document}\\input{s1}\\atrue{}\\input{s2}\\end{document}", "\\newif{\\ifa}\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        # \\providecommand does nothing to a macro of the main file
        ("\\newcommand{\\w}{y}", "\\providecommand{\\w}{n}\\w", "y", []),
        ("\\newcommand{\\w}{y}", "\\renewcommand{\\w}{z}\\providecommand{\\w}{n}\\w", "z", []),
        ("\\ifpdf\\newcommand{\\w}{y}\\fi", "\\providecommand{\\w}{n}\\w", "n", ["\\w"]),
    ],
)
def test_what_the_main_file_says_in_another_way_or_place(main: str, text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text, main)
    assert (found, reported) == (result, tokens)


@pytest.mark.parametrize(
    ("main", "files", "known"),
    [
        ("\\input{config}", {"config.tex": "\\atrue"}, False),
        ("\\input{config}", {"config.tex": "\\newcommand{\\x}{}"}, True),
        ("\\usepackage{own}", {"own.sty": "\\AtBeginDocument{\\atrue}"}, False),
        ("\\usepackage{own}", {"own.sty": "\\metadatatrue\\iflongdata\\setbool{b}{true}"}, True),
        ("\\input{glyphtounicode}", {}, True),
        ("\\input{nosuch}", {}, False),
    ],
)
def test_a_file_of_the_template_may_set_a_switch(main: str, files: dict[str, str], known: bool) -> None:
    found, _, reported = expanded("\\ifa n\\else y\\fi", "\\newif\\ifa" + main, files)
    assert (found, reported) == (("y", []) if known else ("\\ifa n\\else y\\fi", ["\\ifa"]))


STYLE = {"own.sty": "\\newcommand{\\mode}{final}\\newcommand{\\hide}[1]{}\\newtoggle{t}\\toggletrue{t}\\newif\\ifq\\qtrue\\csdef{other}{x}\\newenvironment{env}{}{}"}
OF_MODE = "\\ifthenelse{\\equal{\\mode}{final}}{y}{n}"
OPEN = "\\ifthenelse y\\else n\\fi"


@pytest.mark.parametrize(
    ("main", "files", "text", "result", "tokens"),
    [
        # LaTeX keeps what the template, its class or a package has defined: a test of the text is open, and so is a switch nobody set
        ("", STYLE, "\\providecommand{\\mode}{n}" + OF_MODE, OPEN, ["\\ifthenelse"]),
        ("", {}, "\\providecommand{\\mode}{n}" + OF_MODE, OPEN, ["\\ifthenelse"]),
        ("", STYLE, "{\\providecommand*\\mode{n}\\ifdefempty\\mode{n}{y}}", "{\\ifdefempty n\\else y\\fi}", ["\\ifdefempty"]),
        ("", STYLE, "\\ProvideDocumentCommand{\\mode}{}{n}\\newcommand{\\m}{\\mode}\\IfStrEq{\\m}{final}{y}{n}", "\\IfStrEq y\\else n\\fi", ["\\IfStrEq"]),
        ("", STYLE, "\\providecommand{\\mode}{n}\\expandafter\\ifstrequal\\expandafter{\\mode}{final}{y}{n}", "\\ifstrequal y\\else n\\fi", ["\\ifstrequal"]),
        ("", STYLE, "\\providecommand{\\mode}{}\\ifx\\mode\\empty n\\else y\\fi", "\\ifx\\mode\\empty n\\else y\\fi", ["\\ifx"]),
        ("", STYLE, "\\providetoggle{t}\\iftoggle{t}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        ("", {}, "\\providetoggle{t}\\iftoggle{t}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        ("", STYLE, "\\providebool{q}\\ifq y\\else n\\fi", "\\ifq y\\else n\\fi", ["\\ifq"]),
        ("", STYLE, "\\provideboolean{q}\\ifthenelse{\\boolean{q}}{y}{n}", OPEN, ["\\ifthenelse"]),
        ("", STYLE, "\\providecommand{\\ifq}{\\iffalse}\\ifq y\\else n\\fi", "\\ifq y\\else n\\fi", ["\\ifq"]),
        # the same in the main file, for it and for the sections
        ("\\providecommand{\\mode}{n}\\newif\\ifa\\ifthenelse{\\equal{\\mode}{n}}{\\atrue}{}", STYLE, "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\providetoggle{t}", STYLE, "\\iftoggle{t}{y}{n}", "\\iftoggle y\\else n\\fi", ["\\iftoggle"]),
        ("\\newcommand{\\mode}{n}\\input{own}\\newif\\ifa\\ifthenelse{\\equal{\\mode}{n}}{\\atrue}{}", {"own.tex": "\\renewcommand{\\mode}{final}"}, "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\newcommand{\\mode}{0}\\input{own}\\newif\\ifa\\if0\\mode\\atrue\\fi", {"own.tex": "\\renewcommand{\\mode}{1}"}, "\\ifa n\\else y\\fi", "\\ifa n\\else y\\fi", ["\\ifa"]),
        ("\\providecommand{\\mode}{n}", STYLE, "\\providecommand{\\mode}{m}" + OF_MODE, OPEN, ["\\ifthenelse"]),
        ("\\newcommand{\\mode}{n}\\ifpdf\\renewcommand{\\mode}{final}\\fi", {}, "\\providecommand{\\mode}{m}" + OF_MODE, OPEN, ["\\ifthenelse"]),
        ("\\newcommand{\\mode}{n}\\newcommand{\\set}{\\renewcommand{\\mode}{final}}", {}, "\\providecommand{\\mode}{m}\\set" + OF_MODE, "\\set" + OPEN, ["\\ifthenelse"]),
        # what it prints is the text of the template: an entry, at the first use, when a file of the template names it
        ("", STYLE, "\\providecommand{\\hide}[1]{#1}\\hide{a}\\hide{b}", "ab", ["\\hide"]),
        ("", STYLE, "\\providecommand{\\other}{a}\\other", "a", ["\\other"]),
        ("\\providecommand{\\mode}{n}", STYLE, "\\providecommand{\\mode}{m}\\mode", "n", ["\\mode"]),
        ("", STYLE, "\\ProvideDocumentEnvironment{env}{}{a}{c}\\begin{env}b\\end{env}", "abc", ["env"]),
        # whether a name of such a file is defined
        ("", STYLE, "\\ifdefined\\mode y\\else n\\fi\\ifdef{\\env}{y}{n}", "\\ifdefined\\mode y\\else n\\fi\\ifdef y\\else n\\fi", ["\\ifdefined", "\\ifdef"]),
        ("", STYLE, "\\ifundef\\mode{n}{y}\\ifx\\other\\undefined n\\else y\\fi", "\\ifundef n\\else y\\fi\\ifx\\other\\undefined n\\else y\\fi", ["\\ifundef", "\\ifx"]),
        ("", {}, "\\ifdef{\\own}{}{\\newcommand{\\own}{a}}\\own", "a", ["\\ifdef\\own"]),
        ("", {"own.tex": "\\newbool{q}"}, "\\ifdef{\\ifq}{y}{n}\\ifdefined\\qtrue y\\else n\\fi", "\\ifdef y\\else n\\fi\\ifdefined\\qtrue y\\else n\\fi", ["\\ifdef", "\\ifdefined"]),
        ("", STYLE, "\\newif\\ifa\\ifdefined\\mode\\atrue\\fi\\ifa y\\else n\\fi", "\\ifdefined\\mode\\fi\\ifa y\\else n\\fi", ["\\ifdefined", "\\ifa"]),
        ("", STYLE, "\\ifdef{\\ifq}{}{\\newif\\ifq}\\ifq y\\else n\\fi", "\\ifdef\\else\\fi\\ifq y\\else n\\fi", ["\\ifdef", "\\ifq"]),
        ("", STYLE, "\\ifdef{\\ifq}{}{\\newbool{q}}\\ifbool{q}{y}{n}", "\\ifdef\\else\\fi\\ifbool y\\else n\\fi", ["\\ifdef", "\\ifbool"]),
    ],
)
def test_what_is_provided_may_be_there_already(main: str, files: dict[str, str], text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text, main, files)
    assert (found, reported) == (result, tokens)


@pytest.mark.parametrize(
    ("main", "files", "text", "result"),
    [
        ("", {}, "\\providecommand{\\R}{\\mathbb{R}}$\\R$", "$\\mathbb{R}$"),
        ("", STYLE, "\\providecommand{\\R}[1]{\\mathbb{R}^#1}$\\R2$\\ifdefined\\R y\\else n\\fi", "$\\mathbb{R}^2$y"),
        # Orange saw it defined before
        ("", {}, "\\newcommand{\\mode}{final}\\providecommand{\\mode}{n}" + OF_MODE, "y"),
        ("\\newcommand{\\mode}{final}", {}, "\\providecommand{\\mode}{n}" + OF_MODE, "y"),
        ("\\newcommand{\\mode}{final}\\providecommand{\\mode}{n}", {}, "\\providecommand{\\mode}{n}" + OF_MODE, "y"),
        ("", {}, "\\newcommand{\\m}{a}\\ProvideDocumentCommand{\\m}{}{b}\\m", "a"),
        ("", {}, "\\newtoggle{t}\\toggletrue{t}\\providetoggle{t}\\iftoggle{t}{y}{n}", "y"),
        ("\\newbool{q}\\booltrue{q}", STYLE, "\\providebool{q}\\ifbool{q}{y}{n}", "y"),
        ("", STYLE, "\\newif\\ifa\\atrue\\providecommand{\\ifa}{\\iffalse}\\providecommand{\\afalse}{}\\ifa y\\else n\\fi", "y"),
        # or what the text says behind it holds
        ("", {}, "\\providecommand{\\mode}{n}\\renewcommand{\\mode}{final}" + OF_MODE, "y"),
        ("\\providecommand{\\mode}{n}", {}, "\\renewcommand{\\mode}{final}" + OF_MODE, "y"),
        ("", STYLE, "\\providetoggle{t}\\togglefalse{t}\\iftoggle{t}{n}{y}", "y"),
        ("\\providebool{q}\\booltrue{q}", {}, "\\ifq y\\else n\\fi", "y"),
        ("\\newcommand{\\own}{final}\\newif\\ifa\\ifthenelse{\\equal{\\own}{final}}{\\atrue}{}", STYLE, "\\ifa y\\else n\\fi", "y"),
        # a name of a style file that the text or the main file defines
        ("\\renewcommand{\\mode}{x}", STYLE, "\\ifdefined\\mode y\\else n\\fi", "y"),
        ("\\newif\\ifq", STYLE, "\\ifdefined\\ifq y\\else n\\fi", "y"),
        ("", STYLE, "\\newif\\ifq\\ifdefined\\ifq y\\else n\\fi\\ifq n\\else y\\fi", "yy"),
        ("", {"own.sty": "\\def\\mode@x{}\\mathbb{R}"}, "\\providecommand{\\R}{r}\\providecommand{\\mode}{m}\\R\\mode", "rm"),
    ],
)
def test_what_is_provided_stays_certain(main: str, files: dict[str, str], text: str, result: str) -> None:
    found, _, reported = expanded(text, main, files)
    assert (found, reported) == (result, [])


@pytest.mark.parametrize(
    ("main", "text", "result", "tokens"),
    [
        # one of them has no certain text: both texts stay, and a group behind the test is no argument of the macro
        ("\\newcommand{\\blind}{0}", "\\if1\\blind{n}\\fi\\if0\\blind{y}\\fi", "\\if1\\blind{n}\\fi\\if0\\blind{y}\\fi", ["\\if", "\\if"]),
        ("\\def\\blind{0}", "\\if\\blind1{n}\\else{y}\\fi", "\\if\\blind1{n}\\else{y}\\fi", ["\\if"]),
        ("", "\\newcommand{\\w}{1}\\ifnum1=1 \\renewcommand{\\w}{0}\\fi\\if1\\w{n}\\fi", "\\ifnum1=1 \\fi\\if1\\w{n}\\fi", ["\\ifnum", "\\if"]),
        ("", "\\providecommand{\\blind}{0}\\if1\\blind{n}\\fi", "\\if1\\blind{n}\\fi", ["\\if"]),
        ("\\newif\\ifa\\if@twocolumn\\else\\atrue\\fi", "\\ifa y\\else n\\fi", "\\ifa y\\else n\\fi", ["\\ifa"]),
        # two letters or digits
        ("", "\\newcommand{\\blind}{0}\\if1\\blind{n}\\fi\\if0\\blind{y}\\fi", "{y}", []),
        ("", "\\newcommand{\\blind}{\\m}\\newcommand{\\m}{1}\\unless\\if\\blind1n\\else y\\fi", "y", []),
        ("", "\\newcommand{\\w}[1]{\\if#1ty\\else n\\fi}\\w{t}", "y", []),
        ("\\newcommand{\\blind}{1}\\newif\\ifa\\if1\\blind\\atrue\\fi", "\\ifa y\\else n\\fi", "y", []),
        # what authors write around a text to leave it out: a space and a brace are characters, too
        ("", "\\if0 n\\fi\\if0\n\\section{n}\n\nn\\fi\\if0{n}\\else{y}\\fi\\if 0中\\fi\\if1 \\blind n\\else y\\fi", "{y}y", []),
        # anything else stays as it is
        ("", "\\newcommand{\\w}{10}\\if1\\w y\\else n\\fi", "\\if110y\\else n\\fi", ["\\if"]),
        ("", "\\if0\\section{a}b\\fi", "\\if0\\section{a}b\\fi", ["\\if"]),
        ("\\def\\w{00}", "\\if\\w Text\\fi", "\\if\\w Text\\fi", ["\\if"]),
        ("", "\\newif\\ifa\\if1\\ifa0\\else1\\fi y\\else n\\fi", "\\if11y\\else n\\fi", ["\\if"]),
    ],
)
def test_two_characters_compared(main: str, text: str, result: str, tokens: list[str]) -> None:
    found, _, reported = expanded(text, main)
    assert (found, reported) == (result, tokens)


def test_a_class_switch_in_a_text_that_is_gone_is_named() -> None:
    """Whether ``\\ifcamx`` is a condition, whose ``\\else`` that would be, nobody can tell."""
    text = "\\newif\\ifa\\iftrue\\ifa \\ifcamx n\\else n\\fi\\else\\newcommand{\\o}{\\ifa}\\fi\\fi y"
    assert "\\ifcamx" in expanded(text)[2]
    assert "n" not in expanded("\\newif\\ifcamx" + text)[0]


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
