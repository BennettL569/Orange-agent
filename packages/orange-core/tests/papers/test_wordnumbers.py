r"""Counting and labels (``papers/wordnumbers.py``): Word matches the numbers pdflatex prints."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest
from orange_core.papers import wordnumbers
from orange_core.papers.build import MAIN_FILE
from orange_core.papers.sanitize import BODY_ENVIRONMENTS
from orange_core.papers.wordscan import PRIVATE
from orange_core.papers.wordtex import flatten

from .test_wordtex import make_prepared

SETUP = "\\setcounter{section}{6}\\section{Setup}\n\n"
PIC = "\\includegraphics[width=2cm]{figures/result.png}"
ZERO = SETUP + f"\\begin{{figure}}{PIC}\\caption{{Zero}}\\end{{figure}}\n\n"
REPORT = "\\documentclass{report}\\usepackage{caption}"
MAIN = {  # the main file where it matters; otherwise it loads the package caption
    "a label before caption keeps the section without the caption package": "",
    "algorithm2e counts where an algorithm starts": "\\usepackage{algorithm2e}",
    "algorithm2e with the package caption": "\\usepackage[ruled]{algorithm2e}\\usepackage{caption}",
    "lines of algorithm2e have no number in Word": "\\usepackage[linesnumbered]{algorithm2e}",
    "resume goes on in the group it stands in": "\\usepackage{enumitem}",
    "resume of a named series": "\\usepackage{enumitem}",
    "the package enumerate changes the printed label only": "\\usepackage{enumerate}",
    "theorems with thmtools": "\\usepackage{amsthm,thmtools,thm-restate}",
    "a figure of subfig without a caption takes no number": "\\usepackage{subfig}",
    "chapters": REPORT,
    "appendix in a report": REPORT,
    "a report without chapters": REPORT,
    "chapters before and behind the main matter": REPORT.replace("report", "book"),
    "a continued figure of subfig without a caption": "\\usepackage{subfig}",
    "a start behind resume": "\\usepackage{enumitem}",
    "subequations in subequations with cleveref": "\\usepackage{cleveref}",
    "algorithms within sections": "\\usepackage[section]{algorithm}",
    "algorithms of algorithm2e within chapters": REPORT + "\\usepackage[ruled,algochapter]{algorithm2e}",
    "algorithm2e that stays here, with the package caption": "\\usepackage{algorithm2e}\\usepackage{caption}",
    "the old package subfigure": "\\usepackage{subfigure}",
    "branches that are arguments": "\\usepackage{ifthen,etoolbox}",
    "a condition nobody can decide": "\\usepackage{ifthen}",
    "what a branch sets ends with it": "\\usepackage{ifthen,subfigure}",
    "a figure begun in each branch": "",
    "parts with a short title": "\\usepackage{subfigure}",
    "conditions of etoolbox": "\\usepackage{etoolbox}",
    "switches of the main file": "\\usepackage{etoolbox}\\newbool{long}\\booltrue{long}\\newtoggle{wide}\\newif\\ifshort",
    "own lengths and settings count nothing": "\\usepackage{setspace,makecell,arydshln}\\newlength{\\wide}",
    "commands of the main file": "\\usepackage{amsthm}\\newcommand{\\ourname}{\\textsc{Own}}\\newcommand{\\strong}[1]{\\textbf{#1}}",
    "an unknown command behind a caption": "\\newcommand{\\credit}[1]{\\par{\\footnotesize\\setcounter{enumi}{0}#1}}",
    "a list that goes on in an environment of its own name": "\\usepackage{enumitem}",
    "the label of the list around it, before it changes": "\\usepackage{enumitem}",
    "a condition in a formula and in an algorithm": "\\usepackage{ifpdf,algorithm}",
    "a series goes on in both branches": "\\usepackage{enumitem}\\usepackage{ifpdf}",
    "resume* and start": "\\usepackage{enumitem}",
    "the label of a list around an itemize": "\\usepackage{enumitem}",
    "the counter in its own form": "\\usepackage{enumitem}",
    "rows and labels in the parts of a table": "\\usepackage{caption,subcaption}",
    "a line numbered in a part": "\\usepackage{caption,subcaption}",
    "a line numbered in a part with a width": "\\usepackage{caption,subcaption}",
    "a threeparttable is a further table": "\\usepackage{caption,subcaption,threeparttable}",
    "parts behind the title of parts": "\\usepackage{caption,subcaption}",
    "what the main file does not set": "\\iffalse\\setcounter{section}{5}\\fi\\AtEndDocument{\\setcounter{section}{8}}{\\renewcommand{\\thesection}{G\\arabic{section}}}\\providecommand{\\thesection}{S}",
    "what the main file sets by a command and in a hook": "\\AtBeginDocument{\\setcounter{section}{3}}\\setcounter{section}{6}\\newcommand{\\supp}[1]{\\setcounter{#1}{1}\\renewcommand{\\thefigure}{S\\arabic{figure}}}\\supp{figure}",
    "counters of the main file": "\\setcounter{section}{2}\\counterwithin{figure}{section}\\newcounter{foo}[section]\\renewcommand{\\thefoo}{\\thesection-\\roman{foo}}\\renewcommand{\\thetable}{S\\arabic{table}}\\newcommand{\\supp}{\\setcounter{table}{9}}",
}

# a body -> the number pdflatex (TeX Live 2026) wrote for each label; "??": it has none for it
NUMBERS: dict[str, tuple[str, str]] = {
    # ---- the 17 reported samples
    "sample 1: labels after a heading": (
        "\\setcounter{section}{6}\\section{Setup}\\label{a}\\label{b} Intro.\\label{c}\n\n\\subsection{Sub}\n\\label{d}\n\\label{e}\nWords.\n\nA new paragraph.\\label{f}",
        "a 7, b 7, c 7, d 7.1, e 7.1, f 7.1",
    ),
    "sample 2: label in a row with nonumber": (
        SETUP + "\\begin{equation}z\\end{equation}\n\\begin{align}\\label{a} x&=1 \\nonumber\\\\ &=2\\end{align}\n\\begin{align} x&=1\\label{b}\\\\ y&=2\\notag\\label{c}\\\\ &=3\\nonumber\\\\ &=4\\end{align}\n\\begin{gather}\\label{d} x=1 \\nonumber\\\\ y=2\\\\ z=3\\label{e}\\end{gather}",
        "a 2, b 3, c 4, d 7, e 6",
    ),
    "sample 3a: label after paragraph": (
        SETUP + "\\subsection{Sub}\n\n\\paragraph{Run in.}\\label{a} Words.\n\n\\subparagraph{Deeper.}\\label{b} Words.\n\n\\paragraph*{Star.}\\label{c} Words.",
        "a 7.1, b 7.1, c 7.1",
    ),
    "sample 3b: label in a later sentence": (
        SETUP + "Words. More words here.\\label{a}\n\nNext paragraph.\n\n\\begin{equation}x\\end{equation}\nAfter it.\\label{b}\n\n\\subsection*{No number}\\label{c}\nWords.",
        "a 7, b 7, c 7",
    ),
    "sample 3c: label in itemize and description": (
        SETUP + "\\begin{itemize}\\item\\label{a} One \\item Two \\label{b}\\end{itemize}\n\\begin{description}\\item[Word]\\label{c} Text\\end{description}\n\\begin{enumerate}\\item One\\label{d} \\begin{itemize}\\item\\label{e} inner\\end{itemize}\\end{enumerate}\nBehind.\\label{f}",
        "a 7, b 7, c 7, d 1, e 1, f 7",
    ),
    "sample 4a: refstepcounter by hand": (
        SETUP + f"\\refstepcounter{{algorithm}}\\label{{a}}\\textbf{{Algorithm \\thealgorithm}}\n\nWords.\n\n\\noindent\\refstepcounter{{algorithm}} Words \\label{{b}}.\n\n\\begin{{minipage}}{{5cm}}\\refstepcounter{{algorithm}}\\label{{c}} In a box.\\end{{minipage}} Behind the box.\\label{{d}}\n\n\\refstepcounter{{figure}}\\label{{e}}\n\n\\begin{{figure}}{PIC}\\caption{{C}}\\label{{f}}\\end{{figure}}",
        "a 1, b 2, c 3, d 2, e 1, f 2",
    ),
    "sample 4b: phantomsection": (
        SETUP + "\\phantomsection\\label{a} Words.\n\n\\begin{equation}x\\end{equation}\n\\phantomsection\\label{b} Words.",
        "a 7, b 7",
    ),
    "sample 5a: theorem in a theorem": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\newtheorem{lemma}[theorem]{Lemma}\n\\begin{theorem}\\label{a} Text. \\begin{lemma}\\label{b} Inner. \\end{lemma} More.\\label{c} \\end{theorem}\nBehind.\\label{d}",
        "a 1, b 2, c 1, d 7",
    ),
    "sample 5b: theorem in a figure": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\newtheorem{lemma}[theorem]{Lemma}\n\\begin{theorem} Zero.\\end{theorem}\n\\begin{figure}\\begin{theorem}\\label{a} Text. \\end{theorem}\\caption{C}\\label{b}\\end{figure}\n\\begin{table}\\caption{D}\\label{c}\\begin{lemma}\\label{d} Text. \\end{lemma}\\end{table}",
        "a 2, b 1, c 1, d 3",
    ),
    "sample 6: label at an item with own label": (
        SETUP + "\\begin{enumerate}\\item[Control]\\label{a} First. \\item\\label{b} Counted. \\item[Other]\\label{c} Not. \\item\\label{d} Counted.\\end{enumerate}\n\\begin{enumerate}[label=(\\alph*)]\\item[Control] First. \\label{e}\\item\\label{f} Counted.\\end{enumerate}",
        "a 7, b 1, c 1, d 2, e 7, f (a)",
    ),
    "sample 7: theorem sharing equation counter in subequations": (
        SETUP + "\\newtheorem{theorem}[equation]{Theorem}\\newtheorem{lemma}[equation]{Lemma}\n\\begin{equation}z\\end{equation}\n\\begin{subequations}\\label{a}\\begin{lemma}\\label{b} Text. \\end{lemma}\\begin{equation}x\\label{c}\\end{equation}\\end{subequations}\n\\begin{lemma}\\label{d} Text. \\end{lemma}",
        "a 2, b 2a, c 2b, d 3",
    ),
    "sample 8: label behind the end of a formula or float": (
        SETUP + f"\\begin{{equation}}x\\end{{equation}}\\label{{a}}\n\n\\begin{{equation}}x\\end{{equation}}\n\\label{{b}}\nWords.\n\n\\begin{{align}}x&=1\\\\y&=2\\end{{align}}\\label{{c}}\n\n\\[z\\]\\label{{d}}\n\n\\begin{{enumerate}}\\item Item \\begin{{equation}}x\\end{{equation}}\\label{{e}}\\end{{enumerate}}\n\n\\begin{{figure}}{PIC}\\caption{{C}}\\end{{figure}}\\label{{f}}",
        "a 7, b 7, c 7, d 7, e 1, f 7",
    ),
    "sample 9: label names with spaces and underscores": (
        "\\section{One}\\label{sec:base model}\n\n\\section{Two}\\label{sec:base_model}\n\n\\section{Three}\\label{sec:base  models}\n\nSee \\ref{sec:base model} and \\ref{sec:base_model}.",
        "sec:base model 1, sec:base_model 2, sec:base models 3",
    ),
    "sample 10a: equations within theorems": (
        SETUP + "\\newtheorem{theorem}{Theorem}\n\\numberwithin{equation}{theorem}\n\\begin{theorem} T. \\begin{equation}x\\label{a}\\end{equation}\\end{theorem}\n\\begin{theorem} T. \\begin{equation}x\\label{b}\\end{equation}\\end{theorem}\n\\begin{equation}x\\label{c}\\end{equation}",
        "a 1.1, b 2.1, c 2.2",
    ),
    "sample 10b: after appendix before the first section": (
        SETUP + f"\\numberwithin{{equation}}{{section}}\\numberwithin{{figure}}{{section}}\n\\begin{{equation}}x\\label{{a}}\\end{{equation}}\n\n\\appendix\n\\begin{{equation}}x\\label{{b}}\\end{{equation}}\n\\begin{{figure}}{PIC}\\caption{{C}}\\label{{c}}\\end{{figure}}\n\\section{{App}}\\label{{d}}\n\\begin{{equation}}x\\label{{e}}\\end{{equation}}",
        "a 7.1, b .2, c .1, d A, e A.1",
    ),
    "sample 11a: theorem in restatable": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\newtheorem{lemma}[theorem]{Lemma}\n\\begin{theorem} Zero.\\end{theorem}\n\\begin{restatable}{theorem}{mine}\\label{a} Text. \\end{restatable}\n\\begin{lemma}\\label{b} Text. \\end{lemma}",
        "a 2, b 3",
    ),
    "sample 11b: theorem in a user environment": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\newtheorem{lemma}[theorem]{Lemma}\n\\newenvironment{mythm}{\\small\\begin{theorem}}{\\end{theorem}}\n\\newenvironment{named}[1]{\\begin{lemma}[#1]}{\\end{lemma}}\n\\begin{mythm}\\label{a} Text. \\end{mythm}\n\\begin{named}{Zorn}\\label{b} Text. \\end{named}\nBehind.\\label{c}",
        "a 1, b 2, c 7",
    ),
    # ---- formulas, waiting labels, eqnarray, \tag, subequations
    "eqnarray keeps row numbers on nonumber and starred rows": (
        SETUP + "\\begin{eqnarray}a&=&b\\label{a}\\nonumber\\\\ c&=&d\\label{b}\\\\ e&=&f\\nonumber\\label{c}\\\\ g&=&h\\nonumber\\label{d}\\end{eqnarray}Behind\\label{e} \\begin{eqnarray*}x\\label{f}\\end{eqnarray*}",
        "a 1, b 1, c 2, d 2, e 7, f 2",
    ),
    "a label on the last nonumber row of align waits for the next align": (
        SETUP + "\\begin{align}a&=b\\\\ e&=f\\label{b}\\nonumber\\end{align} \\begin{align}a&=b\\\\c&=d\\label{c}\\end{align}",
        "b 2, c 3",
    ),
    "a waiting label from align is dropped by a following equation": (
        SETUP + "\\begin{align}a&=b\\\\ e&=f\\label{b}\\nonumber\\end{align} \\begin{equation}a=b\\end{equation}\\begin{align}a&=b\\\\c&=d\\end{align}",
        "b ??",
    ),
    "gather does not keep waiting labels and tag works in gather*": (
        SETUP + "\\begin{gather}a=b\\label{a}\\nonumber\\\\ c=d\\tag{X}\\\\ e=f\\label{b}\\\\ g\\nonumber\\label{c}\\end{gather}\\begin{gather*}a=b\\label{d}\\\\ c=d\\tag{X}\\label{e}\\end{gather*}",
        "a 7, b 1, c 7, d 7, e X",
    ),
    "equation*, brackets, tag in brackets, and equation with nonumber": (
        SETUP + "\\begin{equation*}a\\label{a}\\end{equation*}\\[b\\label{b}\\]\\[b\\label{c}\\tag{Z}\\]\\begin{equation}a\\nonumber\\label{d}\\end{equation}\\begin{equation}a\\notag\\end{equation}\\begin{equation}a\\label{e}\\end{equation}",
        "a 7, b 7, c Z, d 1, e 1",
    ),
    "displaymath, double dollars, and inline math keep the outer number": (
        SETUP + "\\begin{displaymath}a\\label{a}\\end{displaymath}$$a\\label{b}$$ $a\\label{c}$",
        "a 7, b 7, c 7",
    ),
    "alignat and flalign keep a waiting label for the next row": (
        SETUP + "\\begin{alignat}{2}a&=b\\label{a}\\nonumber\\\\ c&=d&\\quad e&=f\\end{alignat}\\begin{flalign}a&=b\\label{b}\\nonumber\\\\ c&=d\\end{flalign}",
        "a 1, b 2",
    ),
    "a waiting label in align takes the tag of the next row": (
        SETUP + "\\begin{align}a&=b\\label{a}\\nonumber\\\\ c&=d\\tag{X}\\\\ e&=f\\end{align}",
        "a X",
    ),
    "refstepcounter with tag in equation* and addtocounter in align": (
        SETUP + "\\begin{equation*}a\\refstepcounter{equation}\\tag{\\theequation}\\label{a}\\end{equation*}\\begin{align}a\\\\b\\addtocounter{equation}{5}\\label{b}\\\\c\\label{c}\\end{align}",
        "a 1, b 8, c 9",
    ),
    "subequations parent, inner equations, and redefined theequation": (
        SETUP + "\\begin{subequations}\\label{a}\\begin{equation}x\\label{b}\\end{equation}\\label{c}\\begin{align}x\\label{d}\\\\y\\label{e}\\end{align}\\label{f}\\end{subequations}\\label{g}\\begin{equation}x\\label{h}\\end{equation}\\begin{subequations}\\renewcommand{\\theequation}{\\theparentequation.\\arabic{equation}}\\begin{equation}x\\label{i}\\end{equation}\\end{subequations}",
        "a 1, b 1a, c 1, d 1b, e 1c, f 1, g 7, h 2, i 3.1",
    ),
    "tag using theequation, tag*, and local renewcommand in display math": (
        SETUP + "\\begin{equation}x\\end{equation}\\begin{equation}x\\tag{\\theequation'}\\label{a}\\end{equation}\\begin{equation}\\renewcommand{\\theequation}{A\\arabic{equation}}x\\label{b}\\end{equation}\\begin{align}\\renewcommand{\\theequation}{A\\arabic{equation}}x\\label{c}\\\\ y\\label{d}\\end{align}\\begin{equation}x\\tag*{Q}\\label{e}\\end{equation}\\begin{equation}x\\label{f}\\end{equation}\\begin{subequations}\\begin{equation}x\\tag{\\theequation x}\\label{g}\\end{equation}\\end{subequations}",
        "a 1', b 2, c 3, d 4, e Q, f 5, g 6x",
    ),
    "nested inline aligned inside text does not split an align row": (
        SETUP + "\\begin{align}\\label{a}x&=\\text{$\\begin{aligned}a\\\\b\\end{aligned}$}\\nonumber\\\\&=2\\end{align}",
        "a 1",
    ),
    "a waiting label from align* skips eqnarray to the next align": (
        SETUP + "\\begin{align*}x\\label{a}\\end{align*}\\begin{eqnarray}a&=&b\\label{b}\\\\c&=&d\\nonumber\\label{c}\\end{eqnarray}\\begin{align}y\\end{align}",
        "a 2, b 1, c 2",
    ),
    "a waiting label from align* takes the outer number in gather*": (
        SETUP + "\\begin{align*}x\\label{a}\\end{align*}\\begin{gather*}x\\\\y\\tag{T}\\end{gather*}\\begin{align}y\\end{align}",
        "a 7",
    ),
    "a waiting label from align* skips double dollars to the next align": (
        SETUP + "\\begin{align*}x\\label{a}\\end{align*}$$x$$\\begin{align}y\\end{align}",
        "a 1",
    ),
    "a waiting label from multline with nonumber waits for align": (
        SETUP + "\\begin{multline}x\\label{a}\\nonumber\\end{multline}\\begin{align}y\\end{align}",
        "a 1",
    ),
    "nested subequations add a letter and restore parentequation": (
        SETUP + "\\begin{subequations}\\begin{equation}p\\label{a}\\end{equation}\\begin{subequations}\\begin{equation}p\\label{b}\\end{equation}\\end{subequations}\\begin{equation}p\\label{c}\\end{equation}\\end{subequations}\\begin{equation}p\\label{d}\\end{equation}",
        "a 1a, b 1ba, c 1c, d 3",
    ),
    "intertext at the end leaves a counted empty row": (
        SETUP + "\\begin{align}a&=b\\\\\\intertext{Done}\\end{align}\\begin{equation}a\\label{a}\\end{equation}\\begin{align}\\intertext{Done}a\\label{b}\\end{align}\\begin{align*}x\\\\\\intertext{Done}\\end{align*}\\begin{equation}a\\label{c}\\end{equation}",
        "a 3, b 4, c 5",
    ),
    # ---- floats, parts, captionof, captionsetup, ContinuedFloat, phantomsubcaption, longtable
    "a label before caption has no number with the caption package": (
        ZERO + f"\\begin{{figure}}\\label{{a}}{PIC}\\caption{{C}}\\label{{b}}\\end{{figure}}",
        "a ??, b 2",
    ),
    "a label before caption keeps the section without the caption package": (
        ZERO + f"\\begin{{figure}}\\label{{a}}{PIC}\\caption{{C}}\\label{{b}}\\end{{figure}}",
        "a 7, b 2",
    ),
    "captionsetup type=table in a minipage counts a table and scopes labels": (
        ZERO + "\\begin{minipage}{5cm}\\captionsetup{type=table}\\label{a}\\caption{C}\\label{b}\\end{minipage}\\label{c}",
        "a ??, b 1, c 7",
    ),
    "captionof in center counts a table without clearing earlier labels": (
        ZERO + "\\begin{center}\\label{a}\\captionof{table}{C}\\label{b}\\end{center}\\label{c}",
        "a 7, b 1, c 7",
    ),
    "subfigures before and after a caption and starred subcaptions": (
        ZERO + "\\begin{figure}\\begin{subfigure}{.3\\linewidth}\\label{a}\\caption{s}\\label{b}\\end{subfigure}\\label{c}\\begin{subfigure}{.3\\linewidth}\\label{d}\\end{subfigure}\\begin{subfigure}{.3\\linewidth}\\caption*{s}\\label{e}\\end{subfigure}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{f}\\end{subfigure}\\label{g}\\caption{C}\\label{h}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{i}\\end{subfigure}\\label{j}\\end{figure}",
        "a ??, b 2a, c ??, d ??, e ??, f 2b, g ??, h 2, i 3a, j 2",
    ),
    "two main captions with subfigures in one figure count separate figures": (
        ZERO + "\\begin{figure}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{a}\\end{subfigure}\\caption{C}\\label{b}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{c}\\end{subfigure}\\caption{D}\\label{d}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{e}\\end{subfigure}\\end{figure}",
        "a 2a, b 2, c 3a, d 3, e 4a",
    ),
    "ungrouped phantomsubcaption keeps part mode for the main caption": (
        ZERO + "\\begin{figure}\\phantomsubcaption\\label{a}\\phantomsubcaption\\label{b}\\caption{C}\\label{c}\\end{figure}",
        "a 2a, b 2b, c 2c",
    ),
    "grouped phantomsubcaption leaves the main caption as the whole figure": (
        ZERO + "\\begin{figure}{\\phantomsubcaption\\label{a}}{\\phantomsubcaption\\label{b}}\\caption{C}\\label{c}\\end{figure}",
        "a 2a, b 2b, c 2",
    ),
    "phantomcaption counts a figure without a printed title": (
        ZERO + "\\begin{figure}\\phantomcaption\\label{a}\\end{figure}",
        "a 2",
    ),
    "subcaption in minipages labels both inside and after the caption": (
        ZERO + "\\begin{figure}\\begin{minipage}{5cm}\\subcaption{x}\\label{a}\\end{minipage}\\begin{minipage}{5cm}\\subcaption{x\\label{b}}\\end{minipage}\\caption{C}\\label{c}\\end{figure}",
        "a 2a, b 2b, c 2",
    ),
    "subcaptionbox numbers parts while starred subcaptionbox does not": (
        ZERO + f"\\begin{{figure}}\\subcaptionbox{{x\\label{{a}}}}{{{PIC}}}\\subcaptionbox{{x\\label{{b}}}}{{{PIC}}}\\subcaptionbox*{{x\\label{{e}}}}{{{PIC}}}\\caption{{C}}\\label{{c}}\\end{{figure}}",
        "a 2a, b 2b, e ??, c 2",
    ),
    "ContinuedFloat keeps the figure number and continues subfigure letters": (
        ZERO + "\\begin{figure}\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{x}\\end{subfigure}\\caption{C}\\label{y}\\end{figure}\\begin{figure}\\ContinuedFloat\\begin{subfigure}{.3\\linewidth}\\caption{s}\\label{a}\\end{subfigure}\\caption{C}\\label{b}\\end{figure}",
        "x 2a, y 2, a 2b, b 2",
    ),
    "longtable counts at begin even without a caption or with caption*": (
        SETUP + "\\begin{longtable}{ll}\\label{x}a&b\\\\\\caption{Long}\\label{a}\\\\ a&b\\label{b}\\\\\\end{longtable}\\label{c}\\begin{longtable}{l}a\\\\\\end{longtable}\\begin{longtable}{l}a\\\\\\caption*{S}\\label{d}\\\\\\end{longtable}\\begin{longtable}{l}\\caption{E}\\\\\\caption{E2}\\label{e}\\\\\\end{longtable}",
        "x 1, a 1, b 1, c 7, d 3, e 4",
    ),
    "captionsetup type=table with subtable in a minipage inside a figure": (
        ZERO + f"\\begin{{figure}}\\begin{{minipage}}{{5cm}}\\captionsetup{{type=table}}\\begin{{subtable}}{{2cm}}\\caption{{t}}\\label{{y}}\\end{{subtable}}\\caption{{T}}\\label{{a}}\\end{{minipage}}\\label{{x}}\\begin{{minipage}}{{5cm}}{PIC}\\caption{{C}}\\label{{b}}\\end{{minipage}}\\end{{figure}}",
        "y 1a, a 1, x ??, b 2",
    ),
    "subcaptionbox with a short title and a width, and one without a letter": (
        ZERO + "\\begin{figure}\\subcaptionbox[Short]{Long\\label{a}}{X}\\subcaptionbox*{Q}{X}\\subcaptionbox[S]{L\\label{b}}[2cm][c]{X}\\caption{C}\\label{c}\\end{figure}",
        "a 2a, b 2b, c 2",
    ),
    "captions of algorithms in boxes and figures": (
        SETUP + "\\begin{minipage}{\\linewidth}\\captionof{algorithm}{A}\\label{a}\\end{minipage}\\begin{minipage}{\\linewidth}\\captionsetup{type=algorithm}\\caption{B}\\label{b}"
        "\\end{minipage}\\begin{figure}\\captionof{algorithm}{C}\\label{c}\\end{figure}",
        "a 1, b 2, c 3",
    ),
    # ---- secnumdepth, part, appendix, counters, theorems, aliascnt
    "secnumdepth hides and enables section, paragraph, and subparagraph numbers": (
        SETUP + "\\setcounter{secnumdepth}{0}\\section{B}\\label{a}\\setcounter{secnumdepth}{4}\\subsection{x}\\label{b}\\paragraph{P}\\label{c}\\subparagraph{q}\\label{d}\\setcounter{secnumdepth}{5}\\subparagraph{q}\\label{e}\\setcounter{secnumdepth}{1}\\subsection{x}\\label{f}",
        "a 7, b 7.1, c 7.1.0.1, d 7.1.0.1, e 7.1.0.1.1, f 7.1.0.1.1",
    ),
    "appendix and numberwithin escape groups while renewcommand stays local": (
        SETUP + "{\\appendix\\section{X}\\label{a}}\\section{Y}\\label{b}{\\numberwithin{equation}{section}}\\begin{equation}x\\label{c}\\end{equation}{\\renewcommand{\\theequation}{Z}\\begin{equation}x\\label{d}\\end{equation}}\\begin{equation}x\\label{e}\\end{equation}",
        "a A, b B, c B.1, d Z, e B.3",
    ),
    "starred theorem, proof, and inner lists or equations inside a theorem": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\newtheorem{lemma}[theorem]{Lemma}\n\\newtheorem*{rem}{Rem}\\begin{rem}\\label{a}\\end{rem}\\begin{theorem}\\label{b}\\begin{proof}\\label{c}\\end{proof}\\begin{enumerate}\\item x\\label{d}\\end{enumerate}\\label{e}\\begin{equation}x\\label{f}\\end{equation}\\label{g}\\end{theorem}\\begin{proof}\\label{h}\\end{proof}",
        "a 7, b 1, c 1, d 1, e 1, f 1, g 1, h 7",
    ),
    "newcounter, stepcounter, value, counterwithin, and counterwithout": (
        SETUP + "\\newcounter{c}[section]\\refstepcounter{c}\\label{a}\\stepcounter{c}\\label{b}\\setcounter{c}{4}\\refstepcounter{c}\\label{c}\\section{x}\\refstepcounter{c}\\label{d}\\setcounter{c}{\\value{section}}\\refstepcounter{c}\\label{e}\\renewcommand{\\thec}{C\\arabic{c}}\\refstepcounter{c}\\label{f}\\newcounter{e}\\counterwithin{e}{c}\\refstepcounter{e}\\label{g}\\counterwithout{e}{c}\\refstepcounter{e}\\label{h}\\counterwithin*{e}{section}\\section{q}\\refstepcounter{e}\\label{i}\\numberwithin[\\alph]{e}{section}\\refstepcounter{e}\\label{j}",
        "a 1, b 1, c 5, d 1, e 9, f C10, g C10.1, h 2, i 1, j 9.b",
    ),
    "newaliascnt shares count with theorem and supports its own format": (
        SETUP + "\\newtheorem{theorem}{Theorem}[section]\\newaliascnt{lemma}{theorem}\\newtheorem{lemma}[lemma]{Lemma}\\aliascntresetthe{lemma}\\begin{theorem}\\label{a}\\end{theorem}\\begin{lemma}\\label{b}\\end{lemma}\\setcounter{lemma}{5}\\begin{theorem}\\label{c}\\end{theorem}\\renewcommand{\\thelemma}{L\\arabic{lemma}}\\begin{lemma}\\label{d}\\end{lemma}\\begin{theorem}\\label{e}\\end{theorem}",
        "a 7.1, b 7.2, c 7.6, d L7, e 7.8",
    ),
    "theorems within section, claim within theorem, and numberwithin subsection": (
        SETUP + "\\newtheorem{theorem}{Theorem}[section]\\newtheorem{claim}{Claim}[theorem]\\begin{theorem}\\label{a}\\end{theorem}\\begin{claim}\\label{b}\\end{claim}\\numberwithin{theorem}{subsection}\\subsection{x}\\begin{theorem}\\label{c}\\end{theorem}",
        "a 7.1, b 7.1.1, c 7.1.1",
    ),
    "part uses Roman numerals without resetting section": (
        SETUP + "\\part{x}\\label{a}\\section{y}\\label{b}",
        "a I, b 8",
    ),
    "appendix resets subsection before the first appendix section": (
        "\\section{x}\\subsection{y}\\appendix\\subsection{y}\\label{a}\\begin{equation}x\\label{b}\\end{equation}\\section{z}\\subsection{y}\\label{c}",
        "a .1, b 1, c A.1",
    ),
    "negative equation counter and Alph format at twenty-six": (
        SETUP + "\\setcounter{equation}{-3}\\begin{equation}x\\label{a}\\end{equation}\\setcounter{table}{27}\\renewcommand{\\thetable}{\\Alph{table}}\\setcounter{table}{25}\\refstepcounter{table}\\label{b}",
        "a -2, b Z",
    ),
    "setcounter to sums and to other numbers": (
        SETUP + "\\setcounter{equation}{\\numexpr\\value{section}+2\\relax}\\begin{equation}a\\label{a}\\end{equation}\\setcounter{equation}{\\thesection}\\begin{equation}a\\label{b}\\end{equation}"
        "\\addtocounter{equation}{-\\value{section}}\\begin{equation}a\\label{c}\\end{equation}",
        "a 10, b 8, c 2",
    ),
    # ---- enumitem and four levels
    "enumerate starts at a signed number": (
        SETUP + "\\begin{enumerate}[start=+3]\\item\\label{a}\\end{enumerate}\\begin{enumerate}[start=-1]\\item\\label{b}\\item\\label{c}\\end{enumerate}\\begin{enumerate}[start=0]\\item\\label{d}\\end{enumerate}",
        "a 3, b -1, c 0, d 0",
    ),
    "four nested enumerate levels and custom item labels": (
        SETUP + "\\begin{enumerate}\\label{z}\\item\\label{a}\\begin{enumerate}\\item\\label{b}\\begin{enumerate}\\item\\label{c}\\begin{enumerate}\\item\\label{d}\\end{enumerate}\\end{enumerate}\\item[x]\\label{e}\\end{enumerate}\\label{f}\\item[y]\\label{g}\\end{enumerate}",
        "z 7, a 1, b 1a, c 1(a)i, d 1(a)iA, e 1a, f 1, g 1",
    ),
    "enumitem label, ref, and label* options across levels": (
        SETUP + "\\begin{enumerate}[label=(\\alph*)]\\item\\label{a}\\begin{enumerate}[label=\\roman*)]\\item\\label{b}\\begin{enumerate}[label=\\Alph*.]\\item\\label{c}\\end{enumerate}\\end{enumerate}\\end{enumerate}\\begin{enumerate}[label=(\\alph*),ref=\\alph*]\\item\\label{d}\\begin{enumerate}\\item\\label{e}\\begin{enumerate}\\item\\label{f}\\end{enumerate}\\end{enumerate}\\end{enumerate}\\begin{enumerate}[label=\\arabic*.]\\item\\begin{enumerate}[label*=\\arabic*.]\\item\\label{g}\\begin{enumerate}[label*=\\arabic*]\\item\\label{h}\\end{enumerate}\\end{enumerate}\\end{enumerate}",
        "a (a), b i), c A., d a, e aa, f a(a)i, g 1.1., h 1.1.1",
    ),
    "nested enumerate prefixes inherit custom outer label formats": (
        SETUP + "\\begin{enumerate}\\item a \\begin{enumerate}[label=(\\alph*)]\\item b\\begin{enumerate}\\item\\label{z}\\end{enumerate}\\end{enumerate}\\end{enumerate}\\begin{enumerate}[label=(\\alph*)]\\item a \\begin{enumerate}\\item b\\label{y}\\begin{enumerate}\\item\\label{x}\\begin{enumerate}\\item\\label{w}\\end{enumerate}\\end{enumerate}\\end{enumerate}\\end{enumerate}",
        "z 1((a))i, y (a)a, x (a)(a)i, w (a)(a)iA",
    ),
    "redefined theenumi, setcounter, addtocounter, start, resume, and resume*": (
        SETUP + "{\\renewcommand{\\theenumi}{\\Roman{enumi}}\\begin{enumerate}\\item\\label{a}\\begin{enumerate}\\item\\label{b}\\renewcommand{\\theenumii}{\\arabic{enumii}}\\item\\label{c}\\begin{enumerate}\\item\\label{c3}\\end{enumerate}\\end{enumerate}\\end{enumerate}}\\begin{enumerate}\\renewcommand{\\labelenumi}{[\\theenumi]}\\item\\label{d}\\setcounter{enumi}{7}\\item\\label{e}\\addtocounter{enumi}{1}\\item\\label{f}\\end{enumerate}\\begin{enumerate}[resume]\\item\\label{g}\\end{enumerate}\\begin{enumerate}[start=4]\\item\\label{h}\\end{enumerate}\\begin{enumerate}[resume*]\\item\\label{i}\\end{enumerate}",
        "a I, b Ia, c I2, c3 I(2)i, d 1, e 8, f 10, g 11, h 4, i 5",
    ),
    "redefining theenumi inside or before enumerate with label option": (
        SETUP + "\\begin{enumerate}\\renewcommand{\\theenumi}{\\Alph{enumi}}\\item\\label{a}\\begin{enumerate}\\item\\label{b}\\end{enumerate}\\end{enumerate}\\begin{enumerate}[label=\\arabic*)]\\renewcommand{\\theenumi}{\\Alph{enumi}}\\item\\label{c}\\end{enumerate}{\\renewcommand{\\theenumi}{\\Alph{enumi}}\\begin{enumerate}[label=\\arabic*)]\\item\\label{d}\\end{enumerate}\\begin{enumerate}[label=(\\theenumi)]\\item\\label{e}\\end{enumerate}}",
        "a A, b Aa, c A, d 1), e (A)",
    ),
    "with enumitem a theenumi defined in the list changes the reference and not the label": (
        SETUP + "\\begin{enumerate}\\renewcommand{\\theenumi}{\\Alph{enumi}}\\item\\label{a} x\\begin{enumerate}[label*=.\\arabic*]\\item\\label{b}\\end{enumerate}\\end{enumerate}",
        "a A, b 1..1",
    ),
    "enumitem series with resume* and plain resume": (
        SETUP + "\\begin{enumerate}[series=s,label=Q\\arabic*]\\item\\label{a}\\end{enumerate}\\begin{enumerate}\\item\\label{b}\\end{enumerate}\\begin{enumerate}[resume*=s]\\item\\label{c}\\end{enumerate}\\begin{enumerate}[resume=s]\\item\\label{d}\\end{enumerate}\\begin{enumerate}[resume]\\item\\label{e}\\end{enumerate}",
        "a Q1, b 1, c Q2, d 3, e 4",
    ),
    "short label and mid-list labelenumi or theenumi redefinitions": (
        SETUP + "\\begin{enumerate}[(i)]\\item\\label{a}\\renewcommand{\\labelenumi}{()}\\item\\label{b}\\end{enumerate}\\begin{enumerate}[label=\\arabic*),ref=\\arabic*]\\item\\label{c}\\renewcommand{\\labelenumi}{()}\\item\\label{d}\\renewcommand{\\theenumi}{X}\\item\\label{e}\\end{enumerate}",
        "a (i), b (), c 1, d 2, e X",
    ),
    "inline enumerate* standalone and nested inside enumerate": (
        SETUP + "\\begin{enumerate*}\\item\\label{a}\\end{enumerate*}\\begin{enumerate*}[label=(\\roman*)]\\item\\label{b}\\item\\label{c}\\end{enumerate*}\\begin{enumerate}\\item\\label{d}\\begin{enumerate*}\\item\\label{e}\\end{enumerate*}\\end{enumerate}",
        "a 1, b (i), c (ii), d 1, e 1a",
    ),
    "braced enumitem options, item label box scoping, and description labels": (
        SETUP + "\\begin{enumerate}[{(a)}]\\item\\label{e}\\end{enumerate}\\begin{enumerate}[{label=(\\roman*)}]\\item\\label{f}\\item[\\refstepcounter{figure}\\label{g}]\\label{h}\\item[\\label{i}]\\end{enumerate}\\begin{description}\\item[A\\label{j}] x\\label{k}\\end{description}",
        "e (a), f (i), g 1, h (i), i (i), j 7, k 7",
    ),
    # ---- groups, cells, algorithms, listings
    "algorithm caption, bare captionof, longtable, and itemize": (
        "\\section{One}\\begin{algorithm}\\caption{Al}\\label{a}\\end{algorithm}\\captionof{table}{Of}\\label{b}\\begin{longtable}{l}\\caption{Lo}\\label{c}\\\\ a\\\\\\end{longtable}\\label{d}\\begin{itemize}\\item[It]\\label{e}\\end{itemize}",
        "a 1, b 1, c 2, d 1, e 1",
    ),
    "newenvironment scopes refstepcounter while newcommand does not": (
        SETUP + "\\newenvironment{box1}{\\refstepcounter{figure}}{}\\begin{box1}\\label{a}\\end{box1}\\label{b}\\newcommand{\\mk}[1]{\\refstepcounter{figure}#1}\\mk{\\label{c}}\\label{d}",
        "a 1, b 7, c 2, d 2",
    ),
    "multicolumn cell and tabular row boundary scope refstepcounter": (
        SETUP + "\\begin{tabular}{ll}\\multicolumn{1}{l}{\\refstepcounter{figure}\\label{a}}\\label{b}&c\\\\\\refstepcounter{figure} x\\label{c}\\end{tabular}\\label{d}",
        "a 1, b 7, c 2, d 7",
    ),
    "lstlisting with and without caption option": (
        SETUP + "\\begin{lstlisting}[caption={A b},label=a]\nx\n\\end{lstlisting}\\label{b}\\begin{lstlisting}\nx\n\\end{lstlisting}\\begin{lstlisting}[label={c}]\nx\n\\end{lstlisting}\\begin{lstlisting}[label={d},caption=u]\nx\n\\end{lstlisting}",
        "a 1, b 7, c 7, d 2",
    ),
    # ---- found by a review of the code
    "a formula without a row counts": (
        "\\begin{align}\\end{align}\\begin{gather} \\end{gather}\\begin{multline}\\end{multline}\\begin{align*}\\end{align*}\\begin{equation}x\\label{a}\\end{equation}",
        "a 4",
    ),
    "a starred ContinuedFloat begins anew": (
        f"\\begin{{figure}}{PIC}\\caption{{A}}\\label{{a}}\\end{{figure}}\\begin{{figure}}\\ContinuedFloat*{PIC}\\caption{{A}}\\label{{b}}\\end{{figure}}"
        f"\\begin{{figure}}\\ContinuedFloat{PIC}\\caption{{A}}\\label{{c}}\\end{{figure}}",
        "a 1, b 2, c 2",
    ),
    "a counter with a digit in its name": (
        "\\newcounter{x1}\\refstepcounter{x1}\\label{a}\\newcounter{y}\\numberwithin{y}{x1}\\refstepcounter{y}\\label{b}\\stepcounter{x1}\\refstepcounter{y}\\label{c}",
        "a 1, b 1.1, c 2.1",
    ),
    "short titles, bookmarks and the columns of a table are not carried out": (
        "\\section{A}\\label{a}\\section[B\\stepcounter{section}\\label{q}]{B}\\label{b}\\texorpdfstring{A}{\\stepcounter{section}}\\section{B}\\label{c}",
        "a 1, b 2, c 3",
    ),
    "labels with a number, a bracket or a space at the end": (
        "\\section{A}\\label{s\\thesection}\\section{B}\\label{a[b}\\label{a_b}\\label{a b}\\section{C}\\label{a b }",
        "s1 1, a[b 2, a_b 2, a b 2, a b  3",
    ),
    "a label in the picture of subcaptionbox has no number": (
        f"\\section{{A}}\\begin{{figure}}\\subcaptionbox{{B\\label{{a}}}}{{{PIC}\\label{{b}}}}\\subcaptionbox{{C\\label{{c}}}}{{{PIC}}}\\caption{{m}}\\label{{d}}\\end{{figure}}",
        "a 1a, b ??, c 1b, d 1",
    ),
    "a space in begin": ("\\begin {multline}a\\\\b\\label{a}\\end {multline}\\begin {equation}a\\label{b}\\end {equation}", "a 1, b 2"),
    # ---- found by the second review of the numbers
    "a theorem with a number of its own": (
        "\\newtheorem{innercustomthm}{Theorem}\\newenvironment{customthm}[1]{\\renewcommand\\theinnercustomthm{#1}\\innercustomthm}{\\endinnercustomthm}"
        "\\section{A}\\section{B}\\begin{customthm}{8}\\label{a}T\\end{customthm}\\label{b}",
        "a 8, b 2",
    ),
    "environments started by their commands": (
        SETUP + "\\newenvironment{eqn}{\\equation}{\\endequation}\\newenvironment{al}{\\align}{\\endalign}\\newenvironment{en}{\\enumerate}{\\endenumerate}\\newcommand{\\be}{\\equation}\\newcommand{\\ee}{\\endequation}"
        "\\begin{eqn}x\\label{a}\\end{eqn}\\begin{al}x\\label{b}\\\\y\\label{c}\\end{al}\\begin{en}\\item x\\item\\label{d}\\end{en}\\be x\\label{e}\\ee\\label{f}",
        "a 1, b 2, c 3, d 2, e 4, f 7",
    ),
    "environments of NewDocumentEnvironment": (
        SETUP + "\\newtheorem{theorem}{Theorem}\\NewDocumentEnvironment{thm}{m}{\\begin{theorem}[#1]}{\\end{theorem}}\\begin{thm}{N}\\label{a}\\end{thm}\\label{b}",
        "a 1, b 7",
    ),
    "list with a counter, trivlist, and both in an enumerate": (
        SETUP + "\\newcounter{hyp}\\begin{list}{H\\arabic{hyp}:}{\\usecounter{hyp}\\setcounter{hyp}{3}\\renewcommand{\\thehyp}{H\\arabic{hyp}}}\\item\\label{a} x\\item\\label{b} y\\item[z]\\label{c}\\end{list}"
        "\\begin{list}{(\\alph{hyp})}{\\usecounter{hyp}}\\item\\label{d}\\end{list}"
        "\\begin{enumerate}\\item\\label{e}\\begin{list}{--}{}\\item x\\label{f}\\item y\\end{list}\\item\\label{g}\\begin{trivlist}\\item x\\item y\\end{trivlist}\\item\\label{h}\\end{enumerate}",
        "a H4, b H5, c H5, d 1, e 1, f 1, g 2, h 3",
    ),
    "columns that count": (
        SETUP + "\\newcounter{row}\\newcolumntype{N}{>{\\refstepcounter{row}\\therow}c}\\begin{tabular}{Nl}\\hline\\label{a}&x\\\\\\hline\\label{b}&y\\\\\\multicolumn{1}{c}{q\\label{c}}&z\\\\\\label{d}&w\\\\\\hline\\end{tabular}"
        "\\begin{tabular}{l*{2}{>{\\refstepcounter{row}}l}}a&b\\label{e}&\\label{f}\\\\c\\\\a&\\label{g}\\end{tabular}\\label{h}",
        "a 1, b 2, c 7, d 3, e 4, f 5, g 6, h 7",
    ),
    "algorithm2e counts where an algorithm starts": (
        SETUP + "\\begin{algorithm}\\label{a}\\KwIn{x}\\caption{Sort}\\label{b}\\ForEach{x}{y\\;\\label{c}}\\end{algorithm}\\begin{algorithm}\\caption{Sort}\\label{d}\\end{algorithm}",
        "a 1, b 1, c 1, d 2",
    ),
    "algorithm2e with the package caption": (
        SETUP + "\\begin{algorithm}\\label{a}\\KwIn{x}\\caption{Sort}\\label{b}\\end{algorithm}",
        "a ??, b 1",
    ),
    "resume goes on in the group it stands in": (
        "\\newtheorem{theorem}{Theorem}\\begin{enumerate}[label=(A\\arabic*)]\\item\\item\\end{enumerate}\\begin{theorem}\\begin{enumerate}[label=(\\roman*)]\\item\\item\\item\\end{enumerate}\\end{theorem}"
        "\\begin{enumerate}[resume,label=(A\\arabic*)]\\item\\label{a}\\end{enumerate}\\begin{minipage}{5cm}\\begin{enumerate}[resume*]\\item\\label{b}\\end{enumerate}\\end{minipage}"
        "\\begin{enumerate}[resume*]\\item\\label{c}\\end{enumerate}\\begin{enumerate}[resume]\\item\\label{d}\\end{enumerate}\\begin{enumerate}[resume*]\\item\\label{e}\\end{enumerate}",
        "a (A3), b (A4), c (A4), d 5, e 6",
    ),
    "resume of a named series": (
        "{\\begin{enumerate}[series=s,label=Q\\arabic*]\\item\\label{a}\\end{enumerate}}\\begin{enumerate}[resume=s]\\item\\label{b}\\end{enumerate}{\\begin{enumerate}[resume*=s]\\item\\label{c}\\end{enumerate}}"
        "\\begin{enumerate}[resume*=s,label=R\\arabic*]\\item\\label{d}\\end{enumerate}\\begin{enumerate}[resume*=s]\\item\\label{e}\\end{enumerate}",
        "a Q1, b 2, c Q3, d R4, e Q5",
    ),
    "the package enumerate changes the printed label only": (
        "\\begin{enumerate}[Step 1:]\\item\\label{a}\\begin{enumerate}[(a)]\\item\\label{b}\\begin{enumerate}[{Case} i.]\\item\\label{c}\\end{enumerate}\\end{enumerate}\\end{enumerate}",
        "a 1, b 1a, c 1(a)i",
    ),
    "parts counted by hand": (
        "\\setcounter{figure}{2}\\begin{figure}\\caption{x}\\label{a}\\refstepcounter{subfigure}\\label{b}\\refstepcounter{subfigure}\\label{c}\\end{figure}\\begin{table}\\caption{x}\\refstepcounter{subtable}\\label{d}\\end{table}",
        "a 3, b 3a, c 3b, d 1a",
    ),
    "formulas in a line and stacked lines are groups": (
        SETUP + "$\\refstepcounter{figure}x$\\label{a} \\(\\refstepcounter{figure}x\\)\\label{b} $a$$b$\\label{c} $x\\text{$\\refstepcounter{figure}y$\\label{d}}$ \\shortstack{\\refstepcounter{figure}a\\label{e}\\\\b\\label{f}}\\refstepcounter{figure}\\label{g}",
        "a 7, b 7, c 7, d 7, e 4, f 7, g 5",
    ),
    "a formula of its own in a row": (
        "\\begin{align}x&=\\parbox{3cm}{\\begin{equation}q\\label{a}\\end{equation}}\\\\y&=1\\label{b}\\end{align}\\begin{gather}\\parbox{3cm}{\\[q\\]}\\\\y\\label{c}\\end{gather}",
        "a 1, b 2, c 3",
    ),
    "theorems with thmtools": (
        "\\newtheorem*{rem}{Remark}\\newtheorem{theorem}[equation]{Theorem}\\newtheorem{one}{One}\\newtheorem{two}[one]{Two}\\numberwithin{one}{section}\\section{A}\\begin{rem}\\label{a}\\end{rem}"
        "\\begin{subequations}\\begin{equation}x\\end{equation}\\begin{theorem}\\label{b}\\end{theorem}\\end{subequations}\\begin{two}\\label{c}\\end{two}\\begin{one}\\label{d}\\end{one}",
        "a ??, b 2, c 1, d 1.2",
    ),
    "a figure of subfig without a caption takes no number": (
        f"\\begin{{figure}}\\subfloat[P\\label{{a}}]{{{PIC}}}\\end{{figure}}\\begin{{figure}}\\subfloat[P\\label{{b}}]{{{PIC}}}\\caption{{x}}\\label{{c}}\\end{{figure}}\\begin{{figure}}{PIC}\\caption{{x}}\\label{{d}}\\end{{figure}}",
        "a 1a, b 1a, c 1, d 2",
    ),
    "labelformat": (
        "\\labelformat{equation}{(#1)}\\labelformat{section}{Sec.~#1}\\labelformat{enumii}{\\theenumi.#1}\\section{q}\\begin{equation}x\\label{a}\\end{equation}\\begin{align}x\\label{b}\\\\y\\tag{Q}\\label{c}\\end{align}"
        "\\begin{subequations}\\label{d}\\begin{equation}\\label{e}x\\end{equation}\\end{subequations}\\label{f}\\begin{enumerate}\\item\\begin{enumerate}\\item\\label{g}\\end{enumerate}\\end{enumerate}",
        "a (1), b (2), c (Q), d (3), e (3a), f Sec.~1, g 1.a",
    ),
    "chapters": (
        f"\\section{{Z}}\\label{{a}}\\begin{{equation}}x\\label{{b}}\\end{{equation}}\\chapter{{One}}\\section{{A}}\\section{{B}}\\label{{c}}\\begin{{figure}}{PIC}\\caption{{x}}\\label{{d}}\\end{{figure}}\\chapter{{Two}}\\label{{e}}"
        "\\begin{equation}x\\label{f}\\end{equation}\\subsection{y}\\label{g}\\subsubsection{y}\\label{h}\\chapter*{Q}\\label{i}\\begin{lstlisting}[caption=x,label=j]\nx\n\\end{lstlisting}\\setcounter{chapter}{4}\\begin{table}\\caption{x}\\label{k}\\end{table}",
        "a 0.1, b 1, c 1.2, d 1.1, e 2, f 2.1, g 2.0.1, h 2.0.1, i 2.0.1, j 2.1, k 4.1",
    ),
    "appendix in a report": (
        "\\chapter{One}\\section{A}\\subsection{S}\\appendix\\begin{equation}x\\label{a}\\end{equation}\\subsection{T}\\label{f}\\chapter{B}\\label{b}\\section{C}\\label{c}\\begin{equation}x\\label{d}\\end{equation}\\numberwithin{equation}{section}\\begin{equation}x\\label{e}\\end{equation}",
        "a 1, f .0.2, b A, c A.1, d A.1, e A.1.2",
    ),
    "a report without chapters": ("\\section{A}\\label{a}\\begin{equation}x\\label{b}\\end{equation}\\subsection{B}\\label{c}", "a 0.1, b 1, c 0.1.1"),
    "chapters before and behind the main matter": (
        "\\frontmatter\\chapter{Abstract}\\label{a}\\mainmatter\\chapter{One}\\label{b}\\section{S}\\label{c}\\appendix\\chapter{P}\\label{d}"
        "{\\backmatter\\chapter{Notes}\\label{e}\\section{T}\\label{f}\\begin{figure}X\\caption{x}\\label{g}\\end{figure}}\\chapter{Q}\\label{h}",
        "a ??, b 1, c 1.1, d A, e A, f A.1, g A.1, h B",
    ),
    "subequations in subequations with cleveref": (
        "\\begin{subequations}\\label{a}\\begin{equation}x\\end{equation}\\begin{subequations}\\label{b}\\begin{equation}y\\label{c}\\end{equation}"
        "\\end{subequations}\\begin{equation}z\\label{d}\\end{equation}\\end{subequations}\\begin{equation}w\\label{e}\\end{equation}",
        "a 1, b 1b, c 1ba, d 1c, e 1",
    ),
    "a continued figure of subfig without a caption": (
        "\\begin{figure}\\caption{Main}\\end{figure}\\begin{figure}\\ContinuedFloat\\subfloat[X]{X}\\end{figure}\\begin{figure}\\caption{Next}\\label{a}\\end{figure}",
        "a 1",
    ),
    "a start behind resume": (
        "\\begin{enumerate}\\item\\item\\end{enumerate}\\begin{enumerate}[resume,start=7]\\item\\label{a}\\end{enumerate}\\begin{enumerate}[start=9,resume]\\item\\label{b}\\end{enumerate}"
        "\\begin{enumerate}[resume,start=5,resume]\\item\\label{c}\\end{enumerate}",
        "a 7, b 8, c 9",
    ),
    "algorithms within sections": (
        "\\section{A}\\begin{algorithm}\\caption{F}\\label{a}\\end{algorithm}\\section{B}\\begin{algorithm}\\caption{F}\\label{b}\\end{algorithm}",
        "a 1.1, b 2.1",
    ),
    "algorithms of algorithm2e within chapters": (
        "\\chapter{A}\\begin{algorithm}\\caption{F}\\label{a}\\end{algorithm}\\section{S}\\begin{algorithm}\\caption{F}\\label{b}\\end{algorithm}"
        "\\chapter{B}\\begin{algorithm}\\caption{F}\\label{c}\\end{algorithm}",
        "a 1.1, b 1.2, c 2.1",
    ),
    "forms by def": (
        "\\section{A}{\\def\\thetable{L\\arabic{table}}\\gdef \\thefigure{S\\arabic{figure}}}\\begin{table}\\caption{T}\\label{a}X\\end{table}"
        "\\begin{figure}X\\caption{Y}\\label{b}\\end{figure}\\def\\thetable{T\\arabic{table}}\\begin{table}\\caption{T}\\label{c}X\\end{table}",
        "a 1, b S1, c T2",
    ),
    # ---- found by the third review: conditions, commands that begin an environment
    "a theorem with a title it may not have": (
        "\\section{A}\\section{B}\\newtheorem{inn}{Theorem}\\newenvironment{thmx}[1][]{\\ifx\\relax#1\\relax\\inn\\else\\inn[#1]\\fi}{\\endinn}"
        "\\begin{thmx}\\label{a}T\\end{thmx}\\begin{thmx}[N]\\label{b}T\\end{thmx}\\label{c}",
        "a 1, b 2, c 2",
    ),
    "a command beside its end": (
        "\\section{A}\\section{B}\\newenvironment{bigc}{\\center\\Large}{\\endcenter}\\begin{bigc}W\\label{a}\\end{bigc}"
        "\\begin{figure}\\center X\\caption{C}\\label{b}\\end{figure}\\begin{figure}\\center X\\caption{C}\\label{c}\\end{figure}\\label{d}",
        "a 2, b 1, c 2, d 2",
    ),
    "branches that are arguments": (
        "\\section{A}\\section{B}\\newtheorem{inn}{Theorem}\\newenvironment{thmx}[1][]{\\ifthenelse{\\equal{#1}{}}{\\begin{inn}}{\\begin{inn}[#1]}}{\\end{inn}}"
        "\\newenvironment{thmy}[1][]{\\ifblank{#1}{\\inn}{\\inn[#1]}}{\\endinn}\\newcommand{\\cpt}[2][]{\\ifstrempty{#1}{\\caption{#2}}{\\caption[#1]{#2}}}"
        "\\begin{thmx}\\label{a}T\\end{thmx}\\begin{thmx}[N]\\label{b}T\\end{thmx}\\begin{thmy}\\label{c}T\\end{thmy}\\begin{thmy}[N]\\label{d}T\\end{thmy}"
        "\\begin{figure}X\\cpt{W}\\label{e}\\end{figure}\\begin{figure}X\\cpt[S]{W}\\label{f}\\end{figure}\\ifthenelse{\\equal{x}{y}}{}{\\refstepcounter{table}}\\label{g}",
        "a 1, b 2, c 3, d 4, e 1, f 2, g 1",
    ),
    "a condition nobody can decide": (  # LaTeX takes one branch, and so its count
        "\\section{A}\\section{B}\\begin{figure}X\\ifnum\\value{page}>1 \\caption{A}\\else\\caption{B}\\fi\\label{a}\\end{figure}\\begin{figure}X\\caption{A}\\label{b}\\end{figure}"
        "\\begin{table}\\ifthenelse{\\value{page}>1}{\\caption{A}}{\\caption[S]{A}}\\label{c}\\end{table}\\begin{table}\\caption{A}\\label{d}\\end{table}\\ifnum\\value{page}>9 X\\else Y\\fi\\label{e}"
        "\\ifnum\\value{page}>9 \\ifnum\\value{page}>8 \\refstepcounter{equation}\\fi\\else Y\\fi\\begin{equation}x\\label{f}\\end{equation}",
        "a 1, b 2, c 1, d 2, e 2, f 1",
    ),
    "what a branch sets ends with it": (
        "\\ifnum\\value{page}>9 \\numberwithin{equation}{section}\\else\\fi\\section{A}\\begin{equation}x\\label{a}\\end{equation}"
        "\\begin{figure}\\ifodd\\value{page}\\subfigure[A]{X}\\else\\subfigure[B]{Y}\\fi\\caption{D}\\label{b}\\end{figure}\\begin{figure}Z\\caption{N}\\label{c}\\end{figure}"
        "\\ifcase\\value{page} \\section{Z}\\or\\section{O}\\or\\section{T}\\fi\\section{B}\\label{d}\\ifnum\\value{page}>9 \\stepcounter{equation}\\else\\fi\\label{e}"
        "\\ifthenelse{\\value{page}>9}{\\begin{quote}}{}x\\label{f}\\ifthenelse{\\value{page}>9}{\\end{quote}}{}",
        "a 1, b 1, c 2, d 3, e 3, f 3",
    ),
    "a figure begun in each branch": (
        "\\newenvironment{fig}{\\ifnum\\value{page}>9 \\begin{figure*}\\else\\begin{figure}\\fi}{\\ifnum\\value{page}>9 \\end{figure*}\\else\\end{figure}\\fi}"
        "\\begin{fig}X\\caption{C}\\label{a}\\end{fig}\\begin{figure}Y\\caption{D}\\label{b}\\end{figure}",
        "a 1, b 2",
    ),
    "parts with a short title": (
        "\\begin{figure}\\subfigure[S][Long]{X\\label{a}}\\subfigure[T]{X\\label{b}}\\caption{M}\\label{c}\\end{figure}",
        "a 1(a), b 1(b), c 1",
    ),
    "a form of references stays behind the appendix": (
        "\\labelformat{section}{S#1}\\section{A}\\label{a}\\appendix\\section{B}\\label{b}",
        "a S1, b SA",
    ),
    "algorithm2e that stays here, with the package caption": (
        SETUP + "\\begin{algorithm}[H]\\label{a}\\KwIn{x}\\caption{Sort} y\\;\\end{algorithm}\\begin{algorithm}[t]\\label{b}\\caption{Sort} y\\;\\label{c}\\end{algorithm}",
        "a 1, b ??, c 2",
    ),
    "the old package subfigure": (
        "\\begin{figure}\\subfigure[A]{X\\label{a}}\\subfigure[B]{Y\\label{b}}\\caption{C}\\label{c}\\end{figure}\\begin{table}\\caption{C}\\subtable[A]{X\\label{d}}\\end{table}",
        "a 1(a), b 1(b), c 1, d 1(a)",
    ),
    "the settings of a list count nothing": (
        SETUP + "\\newcounter{hyp}\\begin{list}{H\\arabic{hyp}.}{\\usecounter{hyp}\\setlength{\\itemindent}{0pt}\\frenchspacing}\\item[Own]\\label{a} x {\\stepcounter{hyp}}\\label{b}\\item\\label{c} x\\end{list}",
        "a 7, b 7, c 2",
    ),
    "text and signs count nothing": (
        SETUP + "\\begin{equation}x\\end{equation}\\textbf{B} \\textcolor{red}{x} \\dots\\ \\LaTeX\\ \\today\\ \\cite{x} \\ref{a} \\vspace{1pt}\\noindent $\\mathfrak{A}\\unknownsign$ \\fbox{x}\\label{a}",
        "a 7",
    ),
    # ---- found by the fourth review: conditions of packages, what counts nothing, lists that go on
    "conditions of etoolbox": (
        "\\section{A}\\section{B}\\newtoggle{q}\\begin{figure}X\\ifdef{\\foo}{\\caption{A}}{\\caption{B}}\\label{a}\\end{figure}\\begin{figure}X"
        "\\iftoggle{q}{\\caption{A}}{\\caption{B}}\\label{b}\\end{figure}\\begin{figure}X"
        "\\ifnumcomp{\\value{page}}{>}{9}{\\caption{A}}{\\caption{B}}\\label{c}\\end{figure}\\newtheorem{inn}{Theorem}\\ifdef{\\foo}{\\begin{inn}[A]}{"
        "\\begin{inn}}\\label{d}T\\end{inn}\\ifundef{\\foo}{\\refstepcounter{table}}{}\\label{e}\\ifnumodd{\\value{page}}{\\section{C}}{\\section{D}}\\label{f}"
        "\\begin{figure}X\\caption{N}\\label{g}\\end{figure}",
        "a 1, b 2, c 3, d 1, e 1, f 3, g 4",
    ),
    "switches of the main file": (
        "\\section{A}\\section{B}\\ifbool{long}{\\refstepcounter{table}}{}\\label{a}"
        "\\iftoggle{wide}{\\refstepcounter{table}}{\\refstepcounter{figure}\\refstepcounter{figure}}\\label{b}"
        "\\ifshort\\refstepcounter{table}\\fi\\setbool{long}{false}"
        "\\ifbool{long}{\\refstepcounter{table}}{\\section{C}}\\label{c}\\notbool{long}{\\refstepcounter{table}}{}\\label{d}",
        "a 1, b 2, c 3, d 2",
    ),
    "own lengths and settings count nothing": (
        "\\section{A}\\section{B}\\newlength{\\figw}\\setlength{\\figw}{3cm}"
        "\\begin{figure}\\caption{C}\\includegraphics[width=\\figw]{figures/result.png}\\label{a}\\end{figure}"
        "\\begin{table}\\caption{C}\\setstretch{1.2}\\setcellgapes{3pt}\\makegapedcells\\setlength\\dashlinedash{1pt}"
        "\\begin{tabular*}{\\figw}{l}x\\\\[\\wide] y\\end{tabular*}\\label{b}\\end{table}\\setlength\\wide{1pt}\\label{c}\\sectionmark{x}\\label{d}",
        "a 1, b 1, c 2, d 2",
    ),
    "a condition in a formula and in an algorithm": (
        "\\begin{align}\\ifpdf a\\\\\\else b\\\\\\fi c\\label{a}\\end{align}\\begin{algorithm}\\ifpdf\\caption{A}\\else\\caption{B}\\fi\\label{b}\\end{algorithm}\\begin{algorithm}\\caption{C}\\label{c}\\end{algorithm}",
        "a 2, b 1, c 2",
    ),
    "a series goes on in both branches": (
        "\\begin{enumerate}[series=s]\\item x\\end{enumerate}\\ifpdf\\begin{enumerate}[resume=s]\\item x\\end{enumerate}\\else\\begin{enumerate}[resume=s]\\item x\\end{enumerate}\\fi\\begin{enumerate}[resume=s]\\item\\label{a}x\\end{enumerate}",
        "a 3",
    ),
    "resume* and start": (
        "\\begin{enumerate}\\item x\\end{enumerate}\\begin{enumerate}[start=5,resume*]\\item\\label{a}x\\end{enumerate}\\begin{enumerate}[resume*,label=Q\\arabic*]\\item\\label{b}x\\end{enumerate}\\begin{enumerate}[resume*]\\item\\label{c}x\\end{enumerate}",
        "a 5, b Q6, c 7",
    ),
    "the label of a list around an itemize": (
        "\\begin{enumerate}\\item x\\begin{itemize}\\item x\\begin{enumerate}[label*=\\alph*]\\item\\label{a}x\\end{enumerate}\\end{itemize}\\end{enumerate}",
        "a 1.a",
    ),
    "the counter in its own form": (
        "\\begin{enumerate}[label=(\\roman*),ref=Q\\theenumi]\\item\\label{a}x\\begin{enumerate}[ref=\\theenumi.\\theenumii]\\item\\label{b}x\\end{enumerate}\\end{enumerate}",
        "a Q1, b Q1.a",
    ),
    "what the main file does not set": ("\\section{A}\\label{a}", "a 1"),
    "what the main file sets by a command and in a hook": ("\\section{A}\\label{a}\\begin{figure}X\\caption{C}\\label{b}\\end{figure}", "a 4, b S2"),
    "counters of the main file": (
        "\\section{A}\\refstepcounter{foo}\\label{a}\\begin{figure}X\\caption{C}\\label{b}\\end{figure}\\begin{table}X\\caption{C}\\label{c}\\end{table}",
        "a 3-i, b 3.1, c S1",
    ),
    "words in brackets behind the begin of a quotation": (
        "\\section{A}\\begin{quote}[\\refstepcounter{section}X]\\label{a}\\end{quote}\\vskip\\medskipamount\\label{b}",
        "a 2, b 1",
    ),
    "words in brackets behind a command": ("\\section{A}\\section{B}\\LaTeX [\\refstepcounter{table}x]\\label{a}", "a 1"),
    "commands of the main file": (
        "\\section{A}\\section{B}\\newtheorem{inn}{Theorem}\\begin{inn}[Error of \\ourname]\\label{a}T\\end{inn}Words of \\ourname\\label{b} \\strong{x}\\label{c}",
        "a 1, b 2, c 2",
    ),
    "an unknown command behind a caption": (
        "\\section{A}\\section{B}\\begin{figure}X\\caption{C}\\credit{Me}\\label{a}\\end{figure}\\begin{table}\\caption{C}\\credit{Me}"
        "\\begin{tabular}{l}x\\end{tabular}\\label{b}\\end{table}",
        "a 1, b 1",
    ),
    "a list that goes on in an environment of its own name": (
        "\\newenvironment{steps}{\\enumerate}{\\endenumerate}\\newenvironment{more}{\\enumerate[resume]}{\\endenumerate}\\newenvironment{plain}{"
        "\\begin{enumerate}[resume]}{\\end{enumerate}}\\begin{enumerate}\\item x\\item y\\end{enumerate}\\begin{steps}[resume]\\item\\label{a} z\\end{steps}"
        "\\begin{more}\\item x\\item y\\end{more}\\begin{more}\\item\\label{b} z\\end{more}\\begin{plain}\\item\\label{c} z\\end{plain}"
        "\\begin{plain}\\item\\label{d} z\\end{plain}\\begin{enumerate}[resume]\\item\\label{e} z\\end{enumerate}",
        "a 1, b 3, c 3, d 3, e 3",
    ),
    "the label of the list around it, before it changes": (
        "\\begin{enumerate}\\item x\\begin{enumerate}[label*=.\\arabic*]\\item\\label{a} x\\begin{enumerate}\\renewcommand{\\labelenumi}{(\\roman{enumi})}\\item\\label{b} x\\end{enumerate}"
        "\\renewcommand{\\labelenumi}{()}\\item\\label{c} x\\end{enumerate}\\end{enumerate}\\begin{enumerate}[label=\\Roman*.]\\item x\\begin{enumerate}[label*=\\arabic*.]\\item\\label{d} x\\end{enumerate}\\end{enumerate}",
        "a 1..1, b 1(1..1)i, c 1..2, d I.1.",
    ),
    "a label behind a line of its cell": (
        "\\newcounter{row}\\newcolumntype{N}{>{\\raggedright\\refstepcounter{row}(\\therow)~}p{4cm}}\\begin{table}\\caption{Cap}\\label{t}\\begin{tabular}{Nl} two \\\\ line\\label{a} & x\\\\ three \\\\ line\\label{b} & x\\\\\\end{tabular}\\end{table}\\begin{tabular}{>{\\centering}p{5cm}l}Energy\\refstepcounter{equation}\\\\ $a=b$ (\\theequation)\\label{c} & x\\tabularnewline Mass\\refstepcounter{equation}\\\\ $a=b$ (\\theequation)\\label{d} & y\\tabularnewline\\end{tabular}",
        "t 1, a 1, b 2, c 1, d 2",
    ),
    "rows and labels in the parts of a table": (
        "\\newcounter{row}[table]\\newcommand{\\n}{\\refstepcounter{row}\\therow}\\begin{table}\\caption{F}\\begin{tabular}{ll}\\n&x\\\\\\n&y\\end{tabular}\\end{table}\\begin{table}\\subcaptionbox{A\\label{a}}{\\begin{tabular}{ll}\\n&x\\label{b}\\\\\\n&y\\end{tabular}}\\subcaptionbox{B}{\\begin{tabular}{ll}\\n&z\\label{c}\\\\\\n&w\\end{tabular}}\\caption{All}\\end{table}\\begin{table}\\caption{N}\\subcaptionbox{A}{x\\label{d}}\\subcaptionbox{B\\label{e}}{y\\label{f}}\\subcaptionbox{C}[2cm]{z\\label{g}}\\end{table}",
        "a 2a, b ??, c ??, d 3, e 3b, f 3, g ??",
    ),
    "a threeparttable is a further table": (
        "\\begin{table}\\subfloat[A\\label{a}]{x}\\subfloat[B\\label{b}]{\\begin{threeparttable}\\begin{tabular}{l}x\\end{tabular}\\end{threeparttable}}\\caption{T}\\label{c}\\end{table}"
        "\\begin{table}\\caption{T}\\label{d}\\begin{threeparttable}\\begin{tabular}{l}x\\end{tabular}\\end{threeparttable}\\subcaptionbox{A\\label{e}}{x}\\end{table}"
        "\\begin{table}\\begin{subtable}{4cm}\\begin{threeparttable}\\caption{A}\\label{f}\\begin{tabular}{l}x\\end{tabular}\\end{threeparttable}\\end{subtable}\\caption{T}\\label{g}\\end{table}"
        "\\begin{table}\\ContinuedFloat\\begin{threeparttable}\\caption{T}\\label{h}\\begin{tabular}{l}x\\end{tabular}\\end{threeparttable}\\end{table}",
        "a 1a, b 2a, c 2, d 3, e 4a, f 5a, g 5, h 6",
    ),
    "parts behind the title of parts": (
        "\\begin{table}\\subfloat[A]{x}\\caption{T}\\subfloat[B\\label{a}]{x}\\subfloat[C\\label{b}]{y}\\caption{U}\\end{table}"
        "\\begin{table}\\caption{x}\\begin{tabular}{ll}\\shortstack{\\refstepcounter{enumi}\\label{c}y\\\\z\\label{d}}&\\makecell{\\refstepcounter{enumi}\\label{e}\\\\z\\label{f}}\\end{tabular}\\end{table}",
        "a 2a, b 2b, c 1, d 3, e 2, f 3",
    ),
    "a line numbered in a part": (
        "\\numberwithin{equation}{figure}\\begin{figure}\\subcaptionbox{A\\label{a}}{\\refstepcounter{equation}\\label{b}}\\subcaptionbox{B\\label{c}}{\\refstepcounter{equation}\\label{d}}\\caption{T}\\label{e}\\end{figure}",
        "a 1a, b 0.1, c 1b, d 1.1, e 1",
    ),
    "a line numbered in a part with a width": (  # there the title is counted first
        "\\newcounter{row}[figure]\\begin{figure}\\subcaptionbox{A\\label{a}}[4cm]{\\stepcounter{row}}\\subcaptionbox{B\\label{b}}[4cm]{\\stepcounter{row}}\\refstepcounter{row}\\label{c}\\caption{T}\\end{figure}",
        "a 1a, b 1b, c 3",
    ),
    "a title without a number": (
        "\\section{S}\\captionof*{table}{T}x\\label{a}\\begin{enumerate}\\item A \\captionof*{table}{T}\\begin{tabular}{l}x\\label{b}\\end{tabular}\\end{enumerate}",
        "a 1, b 1",
    ),
}  # fmt: skip


def _unwrap_ref(text: str) -> str:
    found = re.fullmatch(r"\\hyperref\[[^\]]*\]\{(.*)\}", text)
    return found[1] if found else text


@pytest.mark.parametrize("name", list(NUMBERS))
def test_reference_numbers(tmp_path: Path, name: str) -> None:
    body, expected = NUMBERS[name]
    pairs = [item.rsplit(" ", 1) for item in expected.split(", ")]
    probes = "".join(f"\n\nQ{i}: \\ref{{{label}}}." for i, (label, _) in enumerate(pairs))
    prepared = make_prepared(tmp_path, body + probes)
    prepared.generated = {MAIN_FILE: MAIN.get(name, "\\usepackage{caption}")}
    result = flatten(prepared)
    assert not PRIVATE.search(result.tex)
    got = []
    for i, (label, _) in enumerate(pairs):
        match = re.search(rf"(?m)^Q{i}: (.*)\.$", result.tex)
        assert match is not None, f"missing probe Q{i} for {label}"
        got.append(f"{label} {_unwrap_ref(match[1])}")
    assert ", ".join(got) == expected


@pytest.mark.parametrize(
    ("begin", "end"),
    [
        ("\\begin{thm}", "\\end{thm}"),
        ("\\begin{IEEEeqnarray}{c}x", "\\end{IEEEeqnarray}"),
        ("\\begin{compactenum}\\item", "\\end{compactenum}"),
        ("\\begin{SCfigure}\\caption{x}", "\\end{SCfigure}"),
        ("\\NewDocumentEnvironment{own}{+b}{#1}{}\\begin{own}", "\\end{own}"),
    ],
    ids=["theorem of a template", "formula", "list", "float", "arguments the export cannot read"],
)
def test_a_label_in_an_unknown_environment_has_no_number_and_is_reported(tmp_path: Path, begin: str, end: str) -> None:
    body = f"\\section{{A}}\\begin{{enumerate}}\\item {begin}\\label{{a}}\\begin{{center}}\\label{{b}}\\end{{center}}{end}\\label{{c}}\\item\\label{{d}}\\end{{enumerate}}\n\nSee \\ref{{a}}, \\nameref{{b}}, \\ref{{c}}, \\ref{{d}}.\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "See ??, ??, \\hyperref[c]{1}, \\hyperref[d]{2}." in result.tex
    assert [i.key for i in result.issues if i.code == "reference_unresolved"] == ["a", "b"]


@pytest.mark.parametrize(
    ("body", "seen", "missing"),
    [
        ("\\begin{table}\\tbl{Words.}{\\begin{tabular}{l}x\\end{tabular}}\\label{a}\\end{table}\\begin{table}\\caption{T}\\label{b}\\end{table}", "??, \\hyperref[b]{1}", ["a"]),
        ("\\begin{figure}X\\figcaption{Words\\label{a}}\\end{figure}\\label{b}", "??, \\hyperref[b]{7}", ["a"]),
        ("\\myclaim{Yes}\\label{a}\\begin{equation}x\\end{equation}\\label{b}", "??, ??", ["a", "b"]),
        ("\\myclaim{Yes}\\subsection{S}\\label{a}{\\myclaim{Yes}}\\label{b}", "\\hyperref[a]{7.1}, \\hyperref[b]{7.1}", []),
        ("\\ifshort\\begin{equation}x\\end{equation}\\else\\begin{equation}y\\end{equation}\\fi\\label{a}\\begin{equation}y\\label{b}\\end{equation}", "\\hyperref[a]{7}, \\hyperref[b]{2}", []),
        ("\\ifnum\\value{page}>9 \\refstepcounter{equation}\\fi\\label{a}\\begin{equation}y\\label{b}\\end{equation}", "??, \\hyperref[b]{2}", ["a"]),
        ("\\ifodd\\value{page}\\refstepcounter{equation}\\else\\stepcounter{equation}\\fi\\label{a}\\begin{equation}y\\label{b}\\end{equation}", "??, \\hyperref[b]{2}", ["a"]),
        ("\\ifshortpaper{\\refstepcounter{equation}}{}\\label{a}\\ifunknown{x}\\label{b}", "??, ??", ["a", "b"]),
        ("\\begin{figure}X\\caption{C}\\pass{x}{\\refstepcounter{table}}\\label{a}\\end{figure}\\begin{figure}X\\caption{C}\\pass{x}{y}\\label{b}\\end{figure}", "??, \\hyperref[b]{2}", ["a"]),
        ("\\ourstep\\label{a}\\subsection{S}\\ourname\\label{b}", "??, \\hyperref[b]{7.1}", ["a"]),
        ("\\strong{x\\refstepcounter{table}}\\label{a}\\subsection{S}\\strong{x}\\label{b}", "??, \\hyperref[b]{7.1}", ["a"]),
        ("\\textstep\\label{a}\\subsection{S}\\textwords\\label{b}", "??, \\hyperref[b]{7.1}", ["a"]),
        ("\\begin{figure}X\\caption{C}\\subwords{x}\\label{a}\\end{figure}\\begin{figure}X\\caption{C}\\words{x}\\label{b}\\end{figure}", "??, \\hyperref[b]{2}", ["a"]),
        ("\\begin{figure}X\\caption{C}\\textstep\\label{a}\\end{figure}\\opt[x]\\label{b}", "??, ??", ["a", "b"]),
        ("\\ifentryname\\refstepcounter{table}\\else\\section{C}\\fi\\label{a}\\stamp\\label{b}", "??, ??", ["a", "b"]),
        ("\\subsection{S}\\stamp\\label{a}\\begin{figure}X\\caption{C}\\first\\label{b}\\end{figure}", "\\hyperref[a]{7.1}, ??", ["b"]),
    ],
    ids=[
        "table", "caption", "claim", "group", "switch of a template", "one branch counts", "each branch counts something else", "condition of a template", "argument that counts behind a caption",
        "command of the main file", "argument of one", "name of one", "part of a figure", "command of the main file behind a caption",
        "a switch of a class with a name that counts nothing", "commands of the main file defined in any order",
    ],
)  # fmt: skip
def test_a_label_behind_an_unknown_command_has_no_number_and_is_reported(tmp_path: Path, body: str, seen: str, missing: list[str]) -> None:
    prepared = make_prepared(tmp_path, SETUP + body + "\n\nSee \\ref{a}, \\ref{b}.\n")
    prepared.generated = {
        MAIN_FILE: "\\newcommand{\\stamp}{\\label{z}\\ourname}\\newcommand{\\first}{\\textstep}\\newcommand{\\ourname}{\\emph{Own}}\\newcommand{\\ourstep}{\\refstepcounter{table}}\\newcommand{\\textstep}{\\ourstep}"
        "\\newcommand{\\opt}[1][\\ourstep]{#1}\\newcommand{\\strong}[1]{\\textbf{#1}} % \\newcommand{\\ourstep}{}"
    }
    result = flatten(prepared)
    assert f"See {seen}." in result.tex
    assert [i.key for i in result.issues if i.code == "reference_unresolved"] == missing


def test_the_walk_knows_every_environment_a_section_may_use(tmp_path: Path) -> None:
    counted = {*wordnumbers.FLOATS, *wordnumbers.SUBFLOATS, *wordnumbers.ALGORITHMS, *wordnumbers.LISTS, *wordnumbers._THEOREMS, *wordnumbers.NUMBERED_MATH, "algorithmic", "subequations"}
    for name in sorted(name for name in BODY_ENVIRONMENTS if name not in counted and name.removesuffix("*") not in counted):
        arguments = {"minipage": "{3cm}", "multicols": "{2}", "multicols*": "{2}", "tabular": "{c}", "tabular*": "{3cm}{c}", "tabularx": "{3cm}{c}", "longtable": "{c}", "array": "{c}", "alignedat": "{1}", "subarray": "{c}"}.get(name, "")
        result = flatten(make_prepared(tmp_path, f"\\section{{A}}\\begin{{{name}}}{arguments}x\\label{{a}}\\end{{{name}}}\n\nSee \\ref{{a}}.\n"))
        if name not in ("verbatim", "verbatim*"):
            assert re.search(r"See (?:\\hyperref\[a\]\{)?1", result.tex), name


def test_headings_of_chapters(tmp_path: Path) -> None:
    body = "\\chapter{One}\\section{A}\\subsection{B}\\chapter{Two}\\label{c}\\section{C}\\setcounter{section}{4}\\section{D}\\appendix\\chapter{E}\\label{e}\\section{F}\nSee \\cref{c}, \\nameref{c}, \\cref{e}.\n"
    prepared = make_prepared(tmp_path, body)
    tex = flatten(prepared).tex
    for expected in ("\\chapter{One}", "\\section{A}", "\\subsection{B}", "\\chapter{Two}", "\\section{C}", "\\section*{2.5 D}", "\\chapter*{A E}", "\\section*{A.1 F}"):
        assert expected in tex
    assert "See \\hyperref[c]{Chapter 2}, \\hyperref[c]{Two}, \\hyperref[e]{Appendix A}." in tex
    prepared.generated = {MAIN_FILE: "\\documentclass[UTF8]{ctexbook}"}
    tex = flatten(prepared).tex
    assert "\\chapter*{第二章 Two}" in tex and "\\section*{2.1 C}" in tex and "\\hyperref[c]{Chapter 二}" in tex and "\\chapter*{A E}" in tex
    prepared.generated = {MAIN_FILE: "\\documentclass[UTF8,scheme=plain]{ctexbook}"}
    assert "\\chapter{Two}" in flatten(prepared).tex
    prepared.generated = {MAIN_FILE: "\\documentclass[UTF8]{ctexbook}\\ctexset{chapter={number=\\arabic{chapter}}}"}
    tex = flatten(prepared).tex
    assert "\\chapter*{第2章 Two}" in tex and "\\hyperref[c]{Chapter 2}" in tex


def test_headings_numbered_by_ctexset(tmp_path: Path) -> None:
    body = "\\section{甲}\\label{a}\\subsection{乙}\\label{b}\\ctexset{subsection={number=\\alph{subsection}}}\\subsection{丙}\\label{c}\\appendix\\section{丁}\\label{d}\n\n见\\ref{a}、\\ref{b}、\\ref{c}、\\ref{d}。\n"
    prepared = make_prepared(tmp_path, body, language="zh-CN")
    prepared.generated = {MAIN_FILE: "\\documentclass{ctexart}\\ctexset{section={number=\\chinese{section},name={第,节}},subsection/number=(\\chinese{subsection})}"}
    tex = flatten(prepared).tex
    for expected in ("\\section*{第一节 甲}", "\\subsection*{(一) 乙}", "\\subsection*{b 丙}", "\\section*{A 丁}", "见\\hyperref[a]{一}、\\hyperref[b]{(一)}、\\hyperref[c]{b}、\\hyperref[d]{A}。"):
        assert expected in tex


def test_chinese_numerals() -> None:
    for number, words in ((0, "零"), (3, "三"), (10, "十"), (11, "十一"), (20, "二十"), (21, "二十一"), (101, "一百零一"), (110, "一百一十"), (1001, "一千零一"), (2030, "二千零三十")):
        assert wordnumbers.counted("chinese", number) == words


def test_nested_commands_of_the_main_file_end_soon(tmp_path: Path) -> None:
    prepared = make_prepared(tmp_path, "\\section{A}" + "\\id{" * 300 + "x" + "}" * 300 + "\\label{a}See \\ref{a}.\n")
    prepared.generated = {MAIN_FILE: "\\newcommand{\\id}[1]{#1}"}
    assert "See \\hyperref[a]{1}." in flatten(prepared).tex


def test_commands_of_packages_are_defined_when_the_main_file_loads_them(tmp_path: Path) -> None:
    body = "\\providecommand{\\ctexset}[1]{}\\ctexset{section={number=\\Roman{section}}}\\section{A}\\label{a}See \\ref{a}, \\ifdefined\\ctexset yes\\else no\\fi.\n"
    for main, expected in (("\\documentclass{ctexart}", "See \\hyperref[a]{I}, yes."), ("", "See \\hyperref[a]{1}, yes.")):
        prepared = make_prepared(tmp_path, body)
        prepared.generated = {MAIN_FILE: main}
        assert expected in flatten(prepared).tex
    result = flatten(make_prepared(tmp_path, "\\ifdefined\\ctexset yes\\else no\\fi.\n"))
    assert "no." in result.tex and [i.token for i in result.issues] == ["\\ifdefined\\ctexset"]
    prepared = make_prepared(tmp_path, "\\ifdefined\\IfStrEq yes\\else no\\fi.\n")
    prepared.generated = {MAIN_FILE: "\\newcommand{\\notxstring}{x}"}
    assert "no." in flatten(prepared).tex


def test_a_ctexset_ends_with_its_group(tmp_path: Path) -> None:
    prepared = make_prepared(tmp_path, "{\\ctexset{section={number=\\Roman{section},name=Part~}}\\section{A}\\label{a}}\\section{B}\\label{b}\n\nSee \\ref{a}, \\ref{b}.\n")
    prepared.generated = {MAIN_FILE: "\\documentclass{ctexart}"}
    tex = flatten(prepared).tex
    assert "\\section*{Part~I A}" in tex and "\\section*{2 B}" in tex and "See \\hyperref[a]{I}, \\hyperref[b]{2}." in tex


def test_every_letter_of_the_package_enumerate_is_the_number(tmp_path: Path) -> None:
    prepared = make_prepared(tmp_path, "\\begin{enumerate}[A-1]\\item x\\item y\\end{enumerate}\n")
    prepared.generated = {MAIN_FILE: "\\usepackage{enumerate}"}
    assert "\\item {1-1}  x\\item {2-2}  y" in flatten(prepared).tex


def test_a_number_redefined_in_a_list_of_the_package_enumerate_changes_its_labels(tmp_path: Path) -> None:
    body = "\\begin{enumerate}[{Step} 1:]\\renewcommand{\\theenumi}{\\Alph{enumi}}\\item x\\item\\label{a} y\\end{enumerate}\\begin{enumerate}[(i)]\\item x\\end{enumerate}\\begin{enumerate}[1st]\\item x\\end{enumerate}See \\ref{a}.\n"
    for package, expected in (("enumerate", "\\item {{Step} B:} "), ("enumitem", "\\item {{Step} 2:} ")):
        prepared = make_prepared(tmp_path, body)
        prepared.generated = {MAIN_FILE: f"\\usepackage[shortlabels]{{{package}}}"}
        tex = flatten(prepared).tex
        assert expected in tex and "\\begin{enumerate}[(i)]\\item x" in tex and "1{}st" in tex.replace("1st", "1{}st") and "See \\hyperref[a]{B}." in tex


def test_a_subsection_without_a_section_shows_the_number_of_its_references(tmp_path: Path) -> None:
    tex = flatten(make_prepared(tmp_path, "\\subsection{X}\\label{a}\\subsubsection{Y}\\section{Z}\\subsection{V}\n\nSee \\ref{a}.\n")).tex
    for expected in ("\\subsection*{0.1 X}", "\\subsubsection*{0.1.1 Y}", "\\section{Z}", "\\subsection{V}", "See \\hyperref[a]{0.1}."):
        assert expected in tex


def test_lines_of_algorithm2e_are_reported(tmp_path: Path) -> None:
    body = "\\begin{algorithm}\\caption{Sort\\label{a}}\n\\label{b}\\KwIn{x}\\ForEach{x}{y\\;\\label{c}}\\end{algorithm}\nSee \\ref{a}, \\ref{b}, \\ref{c}.\n"
    prepared = make_prepared(tmp_path, body)
    prepared.generated = {MAIN_FILE: "\\usepackage[ruled,linesnumbered]{algorithm2e}"}
    result = flatten(prepared)
    assert "{1}, \\hyperref[b]{1}, ??." in result.tex
    assert [i.key for i in result.issues if i.code == "reference_unresolved"] == ["c"]
    prepared = make_prepared(tmp_path, "\\begin{algorithm}[H]\\nlset{3}\\label{a}X\\;\\caption{Sort}\\label{b}\\end{algorithm}See \\ref{a}, \\ref{b}.\n")
    prepared.generated = {MAIN_FILE: "\\usepackage{algorithm2e,caption}"}
    assert "See ??, \\hyperref[b]{1}." in flatten(prepared).tex


def test_the_caption_of_a_listing_goes_through_the_passes_for_text(tmp_path: Path) -> None:
    body = (
        "\\newcommand{\\sys}{OurTool}\\section{A}\\label{s}\n"
        "\\begin{lstlisting}[caption={Code of \\sys{} in \\ref{s}},label=l]\n\\sys [x]\n\\end{lstlisting}\n"
        "\\begin{lstlisting}\n[y]\n\\end{lstlisting}\nSee \\ref{l}, \\nameref{l}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "\\par Listing~1: Code of OurTool{} in \\hyperref[s]{1}\n" in result.tex and "\n\\sys [x]\n" in result.tex and "\n[y]\n" in result.tex
    assert "See \\hyperref[l]{1}, \\hyperref[l]{Code of OurTool{} in 1}." in result.tex
    assert "\\begin{lstlisting}[caption={Code of \\sys{} in \\ref{s}},label=l]\n" in result.tex  # the source as it is written
    assert {i.code for i in result.issues} == {"environment_as_source"}


def test_a_line_numbered_by_hand_is_an_equation_when_theorems_share_the_counter(tmp_path: Path) -> None:
    body = "\\newtheorem{theorem}[equation]{Theorem}\\begin{theorem}T\\end{theorem}\\refstepcounter{equation}\\label{a}\\newtheorem{t}{T}\\refstepcounter{t}\\label{b}See \\cref{a}, \\cref{b}.\n"
    assert "See \\hyperref[a]{Equation (2)}, \\hyperref[b]{T 1}." in flatten(make_prepared(tmp_path, body)).tex


def test_items_of_a_list_are_paragraphs_with_their_labels(tmp_path: Path) -> None:
    body = "\\newcounter{q}\\begin{list}{Q\\arabic{q}:}{\\usecounter{q}\\setlength{\\itemsep}{0pt}}\n\\item One\\item[Own] Two\\item Three\\end{list}\\begin{trivlist}\\item[\\bf Proof] Four\\item Five\\end{trivlist}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\par\\/{Q1:}  One\\par\\/{Own} Two\\par\\/{Q2:}  Three\\par \\par\\/{\\bf Proof} Four\\par  Five\\par " in result.tex
    assert not result.issues


def test_headings_printed_at_the_section(tmp_path: Path) -> None:
    body = (
        "\\section{One}\n\\setcounter{secnumdepth}{0}\\section{Hidden}\n\\section*{Starred}\n"
        "\\setcounter{secnumdepth}{3}\\appendix\\section{Proofs}\\subsection{Details}\n"
        "\\setcounter{secnumdepth}{4}\\paragraph{Run-in}\n"
    )
    tex = flatten(make_prepared(tmp_path, body)).tex
    for expected in (
        "\\section{One}", "\\section*{Hidden}", "\\section*{Starred}",
        "\\section*{A Proofs}", "\\subsection*{A.1 Details}", "\\paragraph*{A.1.0.1 Run-in}",
    ):  # fmt: skip
        assert expected in tex


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("\\begin{enumerate}\\item One\\item Two\\end{enumerate}", "\\begin{enumerate}\\item One\\item Two\\end{enumerate}"),
        ("\\begin{itemize}\\item\\begin{enumerate}\\item One\\end{enumerate}\\end{itemize}", "\\begin{itemize}\\item\\begin{enumerate}[1.]\\item One\\end{enumerate}\\end{itemize}"),
        ("\\begin{enumerate}\\item\\begin{enumerate}\\item One\\end{enumerate}\\end{enumerate}", "\\begin{enumerate}\\item\\begin{enumerate}[(a)]\\item One\\end{enumerate}\\end{enumerate}"),
        ("\\begin{enumerate}[label=(\\alph*),start=3]\\item One\\item Two\\end{enumerate}", "\\begin{enumerate}[(a)]\\setcounter{enumi}{2}\\item One\\item Two\\end{enumerate}"),
        ("\\begin{enumerate}\\item One\\setcounter{enumi}{5}\\item Two\\end{enumerate}", "\\begin{itemize}\\item {1.}  One\\item {6.}  Two\\end{itemize}"),
        ("\\begin{enumerate}\\item One\\renewcommand{\\labelenumi}{(\\theenumi)}\\item Two\\end{enumerate}", "\\begin{itemize}\\item {1.}  One\\item {(2)}  Two\\end{itemize}"),
        ("\\begin{enumerate}[label=\\fnsymbol*]\\item One\\item Two\\end{enumerate}", "\\begin{itemize}\\item {∗}  One\\item {†}  Two\\end{itemize}"),
        ("\\begin{enumerate}[label=\\fnsymbol*.]\\item One\\item Two\\end{enumerate}", "\\begin{itemize}\\item {∗.}  One\\item {†.}  Two\\end{itemize}"),
    ],
    ids=["plain", "in a list", "second level", "start and style", "setcounter in middle", "renewcommand in middle", "fnsymbol", "fnsymbol with dot"],
)  # fmt: skip
def test_enumerate_items_keep_word_numbering_or_become_text(tmp_path: Path, source: str, expected: str) -> None:
    assert expected in flatten(make_prepared(tmp_path, source + "\n")).tex


@pytest.mark.parametrize(
    ("language", "title", "caption", "cref"),
    [("en", "Quick sort", "Listing~1: Quick sort", "Listing 1"), ("zh-CN", "快速排序", "代码~1~~快速排序", "代码 1")],
)
def test_listing_caption_and_label(tmp_path: Path, language: str, title: str, caption: str, cref: str) -> None:
    body = f"\\begin{{lstlisting}}[caption={{{title}}},label=lst:q]\nx = 1\n\\end{{lstlisting}}\nSee \\ref{{lst:q}}, \\cref{{lst:q}}.\n"
    result = flatten(make_prepared(tmp_path, body, language=language))
    assert f"\\hypertarget{{lst:q}}{{}}\\par {caption}\n" in result.tex
    assert f"See \\hyperref[lst:q]{{1}}, \\hyperref[lst:q]{{{cref}}}." in result.tex
    assert any(i.code == "environment_as_source" and i.detail == "lstlisting" for i in result.issues)


def test_captions_of_algorithms_outside_of_their_environment(tmp_path: Path) -> None:
    body = "\\begin{minipage}{\\linewidth}\\captionof{algorithm}{One}\\label{a}\\end{minipage}\n\\begin{figure}\\captionof{algorithm}{Two}\\end{figure}\nSee \\cref{a}.\n"
    tex = flatten(make_prepared(tmp_path, body)).tex
    assert "\\par Algorithm~1: One\\par " in tex and "\\par Algorithm~2: Two\\par " in tex and "See \\hyperref[a]{Algorithm 1}." in tex


def test_footnote_labels_follow_word_order(tmp_path: Path) -> None:
    body = (
        "\\renewcommand{\\thefootnote}{\\fnsymbol{footnote}}"
        "A\\footnote{First\\label{f1}} B\\footnotemark\\ "
        "\\setcounter{footnote}{0}C\\footnote{Third\\label{f3}}\\footnotetext{Second\\label{f2}}\n"
        "Refs: \\ref{f1}, \\ref{f2}, \\ref{f3}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "A\\footnote{First\\hypertarget{f1}{}} B\\footnote{Second\\hypertarget{f2}{}}\\ \\setcounter{footnote}{0}C\\footnote{Third\\hypertarget{f3}{}}" in result.tex
    assert "Refs: \\hyperref[f1]{1}, \\hyperref[f2]{2}, \\hyperref[f3]{3}." in result.tex
    assert "\\thefootnote" not in result.tex
    assert not result.issues


def test_named_references_for_every_kind(tmp_path: Path) -> None:
    expected = {
        "cnt": ("1", "1", "??"), "star": ("??", "??", "Preface"), "sec": ("Section 1", "Section 1", "Intro"),
        "tn": ("Theorem 1", "Theorem 1", "Main"), "t0": ("Theorem 2", "Theorem 2", "Theorem"),
        "fig": ("Figure 1", "Figure 1", "Short"), "lst": ("Listing 1", "Listing 1", "Code"),
        "fn": ("Footnote 1", "Footnote 1", "??"),
    }  # fmt: skip
    probes = "\n\n".join(f"R_{k}: \\cref{{{k}}} | \\autoref{{{k}}} | \\nameref{{{k}}}." for k in expected)
    body = (
        "{\\newcounter{c}\\refstepcounter{c}\\label{cnt}}\n\\section*{Preface}\\label{star}\n\\section{Intro}\\label{sec}\n"
        "\\newtheorem{theorem}{Theorem}\n\\begin{theorem}[Main]\\label{tn}A\\end{theorem}\n\\begin{theorem}\\label{t0}B\\end{theorem}\n"
        f"\\begin{{figure}}{PIC}\\caption[Short]{{Long title}}\\label{{fig}}\\end{{figure}}\n"
        "\\begin{lstlisting}[caption={Code},label=lst]\nx\n\\end{lstlisting}\nText\\footnote{Note\\label{fn}}.\n\n" + probes
    )
    tex = flatten(make_prepared(tmp_path, body)).tex
    for key, triple in expected.items():
        rendered = " | ".join(val if val == "??" else f"\\hyperref[{key}]{{{val}}}" for val in triple)
        assert f"R_{key}: {rendered}." in tex


def test_setcounter_removes_only_known_numeric_counters(tmp_path: Path) -> None:
    body = "\\setcounter{section}{4}\\setcounter{unknown}{3}\\setcounter{section}{abc}\\section{X}\n"
    tex = flatten(make_prepared(tmp_path, body)).tex
    assert "\\setcounter{section}{4}" not in tex and "\\section*{5 X}" in tex
    assert "\\setcounter{unknown}{3}" in tex and "\\setcounter{section}{abc}" in tex


def test_algorithm_line_label_is_unresolved(tmp_path: Path) -> None:
    body = (
        "\\begin{algorithm}\\caption{Sort}\\label{alg:s}"
        "\\begin{algorithmic}[1]\\State x\\label{line:x}\\end{algorithmic}\\end{algorithm}\n"
        "See \\ref{alg:s} and \\ref{line:x}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "See \\hyperref[alg:s]{1} and ??." in result.tex
    assert [(i.code, i.key) for i in result.issues if i.code == "reference_unresolved"] == [("reference_unresolved", "line:x")]


def test_labels_differing_by_a_space_get_distinct_targets(tmp_path: Path) -> None:
    body = "\\section{One}\\label{sec:a b}\n\\section{Two}\\label{sec:a_b}\n\\section{Three}\\label{sec:ab}\nSee \\ref{sec:a b}, \\ref{sec:a_b}, \\ref{sec:ab}.\n"
    tex = flatten(make_prepared(tmp_path, body)).tex
    assert "\\hypertarget{sec:a_b}{}" in tex and "\\hypertarget{sec:a_b_1}{}" in tex and "\\hypertarget{sec:ab}{}" in tex
    assert "See \\hyperref[sec:a_b]{1}, \\hyperref[sec:a_b_1]{2}, \\hyperref[sec:ab]{3}." in tex


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("\\newtheorem{x}{\\parbox{1cm}{T}}\\begin{x}Words\\end{x}", "\\textbf{\\/{T} 1}"),
        ("\\begin{enumerate}[label=\\fbox{\\arabic*}]\\item A\\label{a}\\end{enumerate}See \\ref{a}.", "See \\hyperref[a]{\\/{1}}."),
        ("\\begin{equation}x\\tag{\\textcolor{red}{X}}\\end{equation}", "x\\qquad\\text{({X})}"),
    ],
    ids=["title of a theorem", "label of an item", "tag"],
)
def test_the_words_at_a_number_go_through_the_passes_for_text(tmp_path: Path, body: str, expected: str) -> None:
    assert expected in flatten(make_prepared(tmp_path, body)).tex


def test_an_algorithm_is_shown_as_it_is_written(tmp_path: Path) -> None:
    source = "\\begin{algorithm}\\stepcounter{section}\\caption{Sort \\thesection}\\label{a b}\\end{algorithm}"
    tex = flatten(make_prepared(tmp_path, source + "\\section{Next}\n")).tex
    assert "\\begin{verbatim}\n" + source + "\n\\end{verbatim}" in tex
    assert "Algorithm~1: Sort 1" in tex and "\\section*{2 Next}" in tex


def test_captions_of_a_longtable_keep_their_titles(tmp_path: Path) -> None:
    body = "\\begin{longtable}{l}\\caption{A}\\label{x}\\\\\\caption{B}\\label{y}\\\\X\\\\\\end{longtable}See \\nameref{x}, \\nameref{y}, \\ref{y}.\n"
    assert "See \\hyperref[x]{A}, \\hyperref[y]{B}, \\hyperref[y]{1}." in flatten(make_prepared(tmp_path, body)).tex


def test_a_list_in_a_box_of_a_cell_keeps_its_labels(tmp_path: Path) -> None:
    body = "\\begin{tabular}{c}\\parbox{3cm}{\\begin{enumerate}[label=(\\roman*),start=3]\\item B\\item[Q] C\\item D\\end{enumerate}}\\end{tabular}\n"
    assert "{{{(iii)}} B\\newline {Q} C\\newline {{(iv)}} D}" in flatten(make_prepared(tmp_path, body)).tex


def test_a_link_has_one_target_and_a_reference_without_a_target_no_link(tmp_path: Path) -> None:
    body = (
        "\\section{A}\\label{w}\\section{B}\\label{w}\\newtheorem{t}{T}\\begin{t}[N\\label{n}]X\\end{t}$x\\label{m}$\\footnote{F\\label{f}}\\footnotemark[1]\n"
        "\\begin{algorithmic}\\State\\refstepcounter{figure}\\label{s}\\end{algorithmic}\\section[Short\\label{q}]{Long}\n"
        "See \\ref{w}, \\nameref{n}, \\ref{m}, \\ref{f}, \\ref{s}, \\ref{q}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "See \\hyperref[w]{2}, \\hyperref[n]{N}, \\hyperref[m]{2}, \\hyperref[f]{1}, 1, ??." in result.tex
    assert re.findall(r"\\hypertarget\{(\w+)\}", result.tex) == ["w", "n", "m", "f"]
    assert "\\hypertarget{m}{}$x$" in result.tex
    assert [i.key for i in result.issues if i.code == "reference_unresolved"] == ["q"]


def test_a_start_that_is_not_understood_is_reported(tmp_path: Path) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{enumerate}[start=\\numexpr2*3\\relax]\\item A\\end{enumerate}\n"))
    assert [(i.code, i.token) for i in result.issues] == [("command_skipped", "start=\\numexpr2*3\\relax")]


_LETTERS = "abcdefghijklmnopqrstuvwxy"


@pytest.mark.parametrize(
    "body",
    [
        "\\newaliascnt{a}{b}\\newaliascnt{b}{a}\\arabic{a}",
        "\\newtheorem{a}[b]{A}\\newtheorem{b}[a]{B}\\begin{a}\\end{a}\\begin{b}\\end{b}",
        "\\newaliascnt{a}{nobody}\\arabic{a}\\begin{enumerate}[start=\\value{a}]\\item\\end{enumerate}",
        "\\newcounter{c0}" + "".join(f"\\newcounter{{c{n}}}[c{n - 1}]" for n in range(1, 1500)) + "\\stepcounter{c0}",
        "".join(f"\\newcounter{{{a}}}\\renewcommand{{\\the{a}}}{{\\the{b}\\the{b}}}" for a, b in itertools.pairwise(_LETTERS)) + "\\newcounter{y}\\thea",
        "".join(f"\\numberwithin{{{a}{b}{c}}}{{{a}{b}{c}x}}\\numberwithin{{{a}{b}{c}x}}{{{a}{b}{_LETTERS[i + 1]}}}" for a in "ab" for b in _LETTERS for i, c in enumerate(_LETTERS[:-1]))
        + "\\theaaa",
        "\\setcounter{part}{10000000000000000000000}\\part{P}\\setcounter{part}{" + "1" * 5000 + "}\\setcounter{section}{2000000000}\\Roman{section}",
        "\\nameref{0}" + "".join(f"\\section{{\\nameref{{{n + 1}}}}}\\label{{{n}}}" for n in range(600)),
        "A\U000f0000B \U0010fffd \U00040000 \U000dffff C",
    ],
    ids=["alias circle", "theorem circle", "alias of nobody", "long chain of counters", "doubling forms", "long chain of forms", "huge numbers", "chain of titles", "private characters"],
)  # fmt: skip
def test_no_input_stops_the_count(tmp_path: Path, body: str) -> None:
    flatten(make_prepared(tmp_path, body + "\n"))


def test_private_characters_of_the_author_stay(tmp_path: Path) -> None:
    assert "A\U00040000B \U000dffff C \U0010fffd" in flatten(make_prepared(tmp_path, "A\U00040000B \U000dffff C \U0010fffd\n")).tex


def test_private_characters_in_code_stay(tmp_path: Path) -> None:
    tex = flatten(make_prepared(tmp_path, "\\verb|a\U00040001b| \n\\begin{verbatim}\nU\U00040002V\U000dffff\n\\end{verbatim}\n")).tex
    assert "\\verb|a\U00040001b|" in tex and "\nU\U00040002V\U000dffff\n" in tex


def test_numbers_in_short_titles_and_copies_of_notes(tmp_path: Path) -> None:
    body = (
        "\\section[Part \\thesection]{T}\\label{x}\\newtheorem{t}{T}\\footnote{\\begin{t}A\\end{t}}\\footnotemark[1]\n"
        "\\section{U}\\label{y}See \\nameref{x}, \\cref{ x, y}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "See \\hyperref[x]{Part 1}, \\hyperref[x]{Section 1}, \\hyperref[y]{Section 2}." in result.tex
    assert result.tex.count("\\footnote{\\par \\textbf{T 1} A\\par }") == 2


def test_report_entries_for_words_at_a_number_name_their_line(tmp_path: Path) -> None:
    body = "Words.\n\\begin{equation}x\n\\tag{\\textcolor{red}{Y}}\\end{equation}\n\\begin{enumerate}\n[start=\\value{nobody}]\\item X\\end{enumerate}\n"
    assert [(i.code, i.line) for i in flatten(make_prepared(tmp_path, body)).issues] == [("command_skipped", 5), ("colour_lost", 3)]


def test_a_long_chain_of_titles_keeps_its_end(tmp_path: Path) -> None:
    body = "\\nameref{0}" + "".join(f"\\section{{\\nameref{{{n + 1}}}}}\\label{{{n}}}" for n in range(51)) + "\\section{End}\\label{51}See \\nameref{51}.\n"
    assert "See \\hyperref[51]{End}." in flatten(make_prepared(tmp_path, body)).tex
