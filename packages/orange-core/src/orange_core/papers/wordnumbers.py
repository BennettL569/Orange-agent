r"""The numbers of a paper: one walk over its text that counts as LaTeX does.

LaTeX keeps the counters, how each is printed (``\thetable``), and what was counted last: ``\label`` takes that one, and
the end of a group or an environment brings back the one before. :func:`numbers` does the same, once, before any other
pass takes the text apart. It decides both which number a thing has and which thing a label belongs to; no other
pass counts or looks for labels. What it does not know may count something: a label in an environment or behind a command
that is neither counted nor in the lists of those that count nothing has no number, which is reported, and not that of what
was counted before. It leaves behind

* ``paper.labels``: each label with the thing (:class:`Counted`) it stands for;
* one private character for each thing (``paper.mark``): first in the title of a heading or a caption, behind
  ``\begin{theorem}[..]`` and ``\item``, at the start of a row of a formula. The pass that rewrites the thing finds it
  there and prints the number. It moves with the text, so a float can be split or moved and keeps its number.

What only counts (``\setcounter``, ``\numberwithin``, ``\newtheorem``, definitions of ``\thetable``) is done with and goes.
"""

from __future__ import annotations

import heapq
import itertools
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from orange_core.i18n import t
from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordmacros import definition_at, definitions
from orange_core.papers.wordscan import (
    PRIVATE,
    Argument,
    Call,
    Edit,
    calls,
    commands,
    environments,
    math_spans,
    read_arguments,
    separators,
)
from orange_core.papers.wordtables import LONGTABLES, STACKED, TABLES, column_argument

if TYPE_CHECKING:
    from orange_core.papers.wordtex import Paper

__all__ = [
    "ALGORITHMS", "COUNTING", "FLOATS", "LISTS", "NUMBERED_MATH", "OF_PACKAGES", "SECTIONS", "STYLE", "SUBFLOATS", "SUBFLOAT_COMMANDS", "Counted", "Label", "counted",
    "formula_rows", "label_name", "numbers", "read_options", "subfloat_title",
]  # fmt: skip

FLOATS = {
    "figure": "figure", "figure*": "figure", "wrapfigure": "figure", "table": "table", "table*": "table", "wraptable": "table",
    "sidewaysfigure": "figure", "sidewaysfigure*": "figure", "sidewaystable": "table", "sidewaystable*": "table",
}  # fmt: skip
SUBFLOATS = frozenset({"subfigure", "subfigure*", "subtable", "subtable*"})
SUBFLOAT_COMMANDS = {"subfloat": "oom", "subcaptionbox": "*omoom", "subfigure": "oom", "subtable": "oom"}
ALGORITHMS = frozenset({"algorithm", "algorithm*"})
NUMBERED_MATH = frozenset({"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray"})
LISTS = frozenset({"itemize", "itemize*", "enumerate", "enumerate*", "description", "description*", "tablenotes", "list", "trivlist"})
SECTIONS = {"chapter": 0, "section": 1, "subsection": 2, "subsubsection": 3, "paragraph": 4, "subparagraph": 5}
# a venue class may define them: without a \newtheorem in the text Orange gives them a title and a counter
_THEOREMS = frozenset(
    "theorem lemma corollary proposition definition remark example assumption conjecture claim observation fact hypothesis problem notation".split()
)
# environments that count nothing (with a star or without): what was counted before them goes on
_PLAIN = frozenset(
    "abstract center quote quotation verse flushleft flushright centering raggedleft raggedright Center FlushLeft FlushRight tabbing minipage boxedminipage "
    "varwidth lrbox multicols samepage sloppypar proof IEEEproof threeparttable adjustbox adjustwidth widetext strip fullwidth landscape turn rotate sideways "
    "tiny scriptsize footnotesize small normalsize large Large LARGE huge Huge singlespace onehalfspace doublespace spacing linenumbers linenomath "
    "math aligned alignedat gathered multlined split cases dcases rcases subarray smallmatrix matrix pmatrix bmatrix Bmatrix vmatrix Vmatrix "
    "verbatim Verbatim minted comment picture overpic tikzpicture tikzcd scope pspicture pgfpicture axis circuitikz forest "
    "tabulary tabu tblr NiceTabular NiceTabularX ruledtabular subcaptiongroup tcolorbox mdframed framed shaded CJK "
    "titlepage frontmatter keyword keywords IEEEkeywords highlights acknowledgments acknowledgements acks".split()
)
# commands that count nothing, besides those of the passes: text and signs, references, the page, settings, floats
_SILENT = _PLAIN | frozenset(
    "underline uline uwave sout hl ul st emph normalem fontsize fontfamily fontseries fontshape linespread ldots dots pounds AA aa AE ae OE oe O o L l "
    "ss i j b c d k r t u v H slash TeX LaTeX LaTeXe today ensuremath enquote foreignlanguage selectlanguage CJKfamily songti heiti kaishu fangsong "
    "zihao char symbol number the value thepage eg ie etal etc cf wrt vs aka Eg Ie Cf num SI si qty unit ang numrange SIrange qtyrange numlist SIlist "
    "qtylist tablenum sisetup ce tikz lettrine verb lstinline cite citet citep citealt citealp citeauthor citeyear citeyearpar citetext citenum "
    "onlinecite Citet Citep Citeauthor parencite autocite nocite hyperref hyperlink hypertarget href url nolinkurl path doi orcidlink autopageref ac acs "
    "acl acf acp acsp aclp acfp Ac Gls Glspl space newline hfil hss vfil vss vtop null break penalty goodbreak filbreak hrule vrule centerline and "
    "thanks newlength settodepth advance dimexpr numexpr hsize vsize wd ht dp dimen fill baselinestretch arraystretch cmidrulekern fboxrule hangindent "
    "hangafter leftmargin rightmargin leftmargini listparindent LTpre LTpost tolerance emergencystretch hyphenation onecolumn twocolumn balance "
    "flushbottom raggedbottom pagestyle thispagestyle enlargethispage needspace Needspace FloatBarrier suppressfloats allowdisplaybreaks linenumbers "
    "nolinenumbers marginpar marginnote arraybackslash botrule colrule tikzset usetikzlibrary lstset setlist theoremstyle creflabelformat crefformat "
    "typeout IEEEPARstart IEEEtriggeratref IEEEtriggercmd IEEEpubidadjcol IEEEpeerreviewmaketitle IEEEdisplaynontitleabstractindextext includesvg "
    "includestandalone epsfig Description legend source tnote tablecomments tablenotetext tablefoot tabnote printbibliography newblock tableofcontents "
    "listoffigures listoftables usecounter makelabel itemindent justifying frenchspacing nonfrenchspacing obeylines stretch clap addvspace "
    "ignorespacesafterend expandafter noexpand empty graphicspath markright pagenumbering setcitestyle citestyle hypersetup urlstyle qedhere qedsymbol "
    "newtheoremstyle declaretheoremstyle crefalias Crefformat crefmultiformat Crefmultiformat crefrangeformat crefrangelabelformat labelcrefformat "
    "setenumerate setitemize setdescription put multiput line vector circle lstdefinestyle lstdefinelanguage lstMakeShortInline mintinline setminted "
    "usemintedstyle tcbset mdfsetup algrenewcommand algnewcommand algorithmicrequire algorithmicensure SetKw SetKwInOut SetKwInput SetKwData "
    "SetKwFunction SetKwProg SetKwComment SetKwRepeat SetAlgoLined SetAlgoNoLine SetAlgoNoEnd SetAlgoSkip SetAlgoVlined RestyleAlgo DontPrintSemicolon "
    "PrintSemicolon LinesNumbered LinesNumberedHidden AtBeginEnvironment AtEndEnvironment BeforeBeginEnvironment AfterEndEnvironment apptocmd pretocmd "
    "patchcmd NewCommandCopy sectionmark subsectionmark setstretch SetSinglespace setdisplayskipstretch setcellgapes makegapedcells ADLnullwide "
    "dashlinedash dashlinegap cellspacetoplimit cellspacebottomlimit clineB theadalign floatplacement floatstyle restylefloat fnbelowfloat topfraction "
    "setfnsymbol footnoterule footref fancyhead fancyfoot fancyhf lhead titlespacing titleformat titlecontents newgeometry restoregeometry afterpage "
    "topmargin oddsidemargin hoffset voffset maxdepth raggedcolumns flushcolumns columnbreak nobalance columnseprule bookmark belowpdfbookmark "
    "currentpdfbookmark DeclareCaptionFont DeclareCaptionLabelFormat DeclareCaptionStyle clearcaptionsetup epigraph blockquote foreignquote "
    "setquotestyle MakeUppercase MakeLowercase lsstyle SetTracking DisableLigatures guillemotleft guillemotright quotedblbase quotesinglbase "
    "guilsinglleft guilsinglright oldstylenums romannumeral nicefrac sfrac euro EUR celsius ohm micro perthousand degree Checkmark XSolid XSolidBrush "
    "CheckmarkBold Letter HandRight male female smiley Circle CIRCLE Square ch cancel uuline xout dashuline dotuline so caps setul smaller larger "
    "relsize censor nohyphens showhyphens hyp discretionary added deleted replaced highlight missingfigure listoftodos listofalgorithms listof todototoc "
    "modulolinenumbers resetlinenumber fvset RaggedRight RaggedLeft Centering filcenter lipsum blindtext Blindtext kant defcitealias citetalias "
    "citepalias citefullauthor Citealt Citealp crefdefaultlabelformat Nameref Vref vrefrange fullref getrefnumber getpagerefnumber swapnumbers "
    "displaybreak raisetag displaystyle scriptstyle bm boldsymbol overset stackrel bigl jot DeclareMathSymbol tikzstyle algrenewtext algdef "
    "reversemarginpar normalmarginpar hbadness hfuzz vbadness hfilneg raise lower moveleft moveright leaders obeyspaces language message wlog appto "
    "preto undef newrobustcmd renewrobustcmd robustify day month year time maketitle newsavebox savebox sbox usebox vbox "
    "vglue hglue normalbaselines tcbox reflectbox shadowbox doublebox ovalbox trimbox clipbox newtcolorbox SetCell SetRow SetTblrInner NiceMatrixOptions IEEEQED IEEEQEDhere titleline".split()
)
_SILENT_NAMES = re.compile(r"(?!if)(?:(?:text|math|fa[A-Z]|pgf|acr|gls|bib|headrule|footrule)[A-Za-z]*|[A-Za-z]+(?:name|sep|skip|skipamount|penalty|width|height|font|color))")
_NO_LABEL = frozenset({"label", "setcounter", "addtocounter", "stepcounter", "newcounter"})  # of those the walk carries out: they leave alone what a label shows
STYLE = r"\\(arabic|roman|Roman|alph|Alph|fnsymbol|chinese)"
_ENUMS = ("enumi", "enumii", "enumiii", "enumiv")
# how LaTeX prints a counter, and how \ref prints it when that is not the same; any other one is \arabic
_FORMS = {
    "thepart": "\\Roman{part}", "thesubsection": "\\thesection.\\arabic{subsection}", "thesubsubsection": "\\thesubsection.\\arabic{subsubsection}",
    "theparagraph": "\\thesubsubsection.\\arabic{paragraph}", "thesubparagraph": "\\theparagraph.\\arabic{subparagraph}",
    "thesubfigure": "\\alph{subfigure}", "thesubtable": "\\alph{subtable}", "refsubfigure": "\\thefigure\\thesubfigure", "refsubtable": "\\thetable\\thesubtable",
    "theenumii": "\\alph{enumii}", "theenumiii": "\\roman{enumiii}", "theenumiv": "\\Alph{enumiv}",
    "labelenumi": "\\theenumi.", "labelenumii": "(\\theenumii)", "labelenumiii": "\\theenumiii.", "labelenumiv": "\\theenumiv.",
    "refenumii": "\\theenumi\\theenumii", "refenumiii": "\\theenumi(\\theenumii)\\theenumiii", "refenumiv": "\\refenumiii\\theenumiv",
}  # fmt: skip
# what starts anew in a chapter; all but the footnote have its number in front of theirs
_IN_CHAPTERS = ("section", "figure", "table", "equation", "lstlisting", "footnote")
_WITHIN = {
    "section": ["subsection"], "subsection": ["subsubsection"], "subsubsection": ["paragraph"], "paragraph": ["subparagraph"],
    "figure": ["subfigure"], "table": ["subtable"],
}  # fmt: skip
_COUNTERS = (
    "part", *list(SECTIONS)[1:], "figure", "table", "subfigure", "subtable", "equation", "parentequation", "algorithm", "lstlisting", "footnote", *_ENUMS, *_THEOREMS
)  # fmt: skip
_WITHOUT_ROWS = frozenset({"equation", "displaymath", "$$", "multline"})
_KEEPS_LABELS = frozenset({"align", "alignat", "flalign", "multline"})  # until a row has a number, also one of the next such formula
_TOKEN = re.compile("\\\\([A-Za-z]+)|\\\\.|[{}&$]|" + PRIVATE.pattern, re.S)
_DEFINED = re.compile(r"\\(g?)def\s*\Z")
_FORM = re.compile(r"\\((?:the|label|ref)[A-Za-z]+)\s*")
_STYLED = re.compile(STYLE + r"\s*\{([^{}\\]+)\}")
_SHORT_LABEL = re.compile(r"\{[^{}]*\}|(?<![A-Za-z])[AaIi](?![A-Za-z])|1")  # [(i)], [Step 1:], but not [nosep]
_LABEL = re.compile(r"[^{}\\%#]+")
_REGISTERS = re.compile(r"\\new(?:length|savebox|box|dimen|skip|muskip|count|toks)\s*\{?\s*\\([A-Za-z]+)")  # what these declare is no command
_LABELLING = re.compile(r"\\(?:refstepcounter|[a-z]*caption[a-z]*|(?:sub)*(?:section|paragraph)|chapter|part|item)(?![A-Za-z])")
_WORD = re.compile(r"\\([A-Za-z]+)")
_FORMULAS = re.compile(r"\$[^$]*\$|\\math[a-z]+")
_PACKAGES = re.compile(r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\]\s*)?\{([^{}]*)\}")
_ALGORITHMS_WITHIN = re.compile(
    r"\\(?:usepackage|RequirePackage)\s*\[(?:[^\]]*,)?\s*(?:algo)?((?:sub)*section|chapter)\s*(?:,[^\]]*)?\]\s*\{[^{}]*(?<![a-z])algorithm(?:2e)?(?![a-z])"
)
_NEEDS = {  # what shows that the paper has it: what the text could not do without a package, and what the class is
    "caption": re.compile(
        r"\\(?:captionof|captionsetup|ContinuedFloat|subfloat|subcaption|subcaptionbox|phantomcaption|phantomsubcaption)(?![A-Za-z])|\\caption\*|\\begin\{sub(?:figure|table)"
    ),
    "subfigure": re.compile(r"\\sub(?:figure|table)(?![A-Za-z])"),  # the old package: its commands
    "enumitem": re.compile(r"\\begin\{enumerate\*?\}\s*\[[^\]]*=|\\setlist(?![A-Za-z])"),
    "numbered lines": re.compile(r"linesnumbered|\\(?:LinesNumbered|l?nl(?:set)?)(?![A-Za-z])"),  # of algorithm2e
    "chapters": re.compile(r"\\chapter(?![A-Za-z])|\\documentclass\s*(?:\[[^\]]*\]\s*)?\{(?:(?:ext)?(?:report|book)|scr(?:reprt|book)|memoir|ctex(?:rep|book))\}"),
    "chinese chapters": re.compile(r"\\documentclass(?!.*scheme\s*=\s*plain)\s*(?:\[[^\]]*\]\s*)?\{ctex(?:book|rep)\}", re.S),
}
_LINE_COMMANDS = {"intertext": "m", "shortintertext": "m"}
_DEEPEST, _LONGEST = 100, 1000  # forms within forms, and what they print: nobody writes more, and it has to end


@dataclass
class Counted:
    """A thing LaTeX counts, or one that has only a title."""

    kind: str  # "chapter", "section", "appendix", "figure", "table", "equation", "theorem", "item", "algorithm", "listing", "footnote", or "" for a counter of the paper
    number: str = ""  # what \ref prints; "": it is not counted
    shown: str = ""  # what stands at the thing itself: "(3)", "(a)", the label of an item
    title: str = ""  # what \nameref prints: set by the pass that prints the title
    name: str = ""  # of a theorem
    part: str = ""  # of a sub-figure: what \subref prints
    form: str = ""  # of an item: its label, with \arabic* for the number
    n: int = 0  # of an item
    missing: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # "number", "title": the entries for references in it, once resolved


@dataclass
class Label:
    anchor: str  # the name of the link target
    thing: Counted | None = None  # None: nothing was counted before it
    named: Counted | None = None  # what \nameref prints the title of


class _Scope(NamedTuple):
    """What the end of a group brings back."""

    thing: Counted | None = None  # \@currentlabel
    named: Counted | None = None  # \@currentlabelname
    formats: dict[str, str] = {}  # noqa: RUF012 - the local definitions of \thetable and the like; only _Walk.everywhere changes one in place
    float: str = ""  # \@captype
    caption: Counted | None = None  # of this float, once it has one
    part: bool = False  # in a sub-float
    list: str = ""  # the counter of the innermost list, "" when it does not count
    bullet: str | None = None  # what stands at each item of a ``list`` without a counter
    depth: int = 0  # of the enumerations
    resumed: str = ""  # by which name this enumeration goes on in a later one
    again: dict[str, str] = {}  # noqa: RUF012 - the forms of the list that this one repeats: a further one repeats them, too
    series: tuple[str, ...] = ()  # what goes on from this list
    lists: dict[str, tuple[int, dict[str, str]]] = {}  # noqa: RUF012 - such a name -> last number and forms, for resume
    math: bool = False  # in a formula
    display: bool = False  # in one of its own line
    main_matter: bool = True  # where a chapter has a number


def label_name(label: str) -> str:
    """A label as LaTeX reads it: several spaces are one, also in front of it and behind it."""
    return re.sub(r"\s+", " ", label)


def read_options(text: str) -> dict[str, str]:
    """``key=value`` options; the commas and signs in braces are not theirs."""
    group = read_group(text, skip_space(text, 0))
    if group is not None and not text[group[1] :].strip():  # LaTeX takes braces around all of them away
        text = group[0]
    out: dict[str, str] = {}
    start = depth = 0
    for i, ch in enumerate(text + ","):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if ch == "," and depth <= 0:
            key, _, value = text[start:i].partition("=")
            value = value.strip()
            if key.strip():
                out.pop(key.strip(), None)  # the order is that of the last ones
                out[key.strip()] = value[1:-1] if value.startswith("{") and value.endswith("}") else value
            start = i + 1
    return out


def subfloat_title(name: str, arguments: Sequence[Argument | None]) -> Argument | None:
    """The one of the arguments of a command of ``SUBFLOAT_COMMANDS`` that is printed as its title."""
    return arguments[2] if name == "subcaptionbox" else arguments[1] or arguments[0]


def counted(style: str, n: int) -> str:
    """The number ``n`` in the style ``arabic``, ``roman``, ``alph``, ``Alph`` .. of LaTeX, which has no letter for zero."""
    if style == "arabic":
        return str(n)
    if style == "chinese" and n == 0:
        return "零"
    if n <= 0:
        return ""
    if style in ("alph", "Alph") and n <= 26:
        return chr((96 if style == "alph" else 64) + n)
    if style in ("roman", "Roman") and n < 100_000:
        out = ""
        for mark, value in (("m", 1000), ("cm", 900), ("d", 500), ("cd", 400), ("c", 100), ("xc", 90), ("l", 50), ("xl", 40), ("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1)):
            out += mark * (n // value)
            n %= value
        return out if style == "roman" else out.upper()
    if style == "fnsymbol" and n <= 9:
        return ("∗", "†", "‡", "§", "¶", "‖", "∗∗", "††", "‡‡")[n - 1]
    if style == "chinese" and n < 10_000:
        digits = [(n // value % 10, unit) for value, unit in ((1000, "千"), (100, "百"), (10, "十"), (1, ""))]
        words = re.sub("零+", "零", "".join("零一二三四五六七八九"[digit] + unit * (digit > 0) for digit, unit in digits)).strip("零")
        return words.removeprefix("一") if n < 20 and n >= 10 else words
    return str(n)


class _State(NamedTuple):
    """What a branch LaTeX may not take can change."""

    values: dict[str, int]
    formats: dict[str, str]
    children: dict[str, list[str]]
    captions: set[str]
    series: dict[str, int]
    scope: _Scope


def formula_rows(body: str, kind: str) -> list[tuple[int, int, int, bool, Call | None]]:
    r"""The rows of a formula of the environment ``kind``: where each starts and ends, where the next one starts, whether LaTeX
    counts it also when it is empty (the last one), and the line of text (``\intertext``) that follows it."""
    out: list[tuple[int, int, int, bool, Call | None]] = []
    start = 0
    for words in [*calls(body, _LINE_COMMANDS), None]:
        stop = words.start if words else len(body)
        cuts = [] if kind in _WITHOUT_ROWS or "\\" not in body[start:stop] else [(start + a, start + b) for a, b, mark in separators(body[start:stop]) if mark != "&"]
        for a, b in cuts:
            out.append((start, a, b, True, None))
            start = b
        out.append((start, stop, words.end if words else stop, words is None, words))
        start = words.end if words else stop
    return out


def numbers(paper: Paper, handled: Collection[str] = ()) -> None:
    """Count, and give each label the thing it stands for. ``handled``: the commands of the other passes, which count nothing."""
    _Walk(paper, _SILENT.union(handled)).run()


class _Walk:
    def __init__(self, paper: Paper, silent: Collection[str]) -> None:
        self.paper, self.text = paper, paper.text
        self.edits: list[Edit] = []
        self.values = dict.fromkeys(_COUNTERS, 0) | {"secnumdepth": 3}
        self.formats = dict(_FORMS)
        self.children = {parent: list(children) for parent, children in _WITHIN.items()}
        self.same: dict[str, str] = {}  # a counter that is another one under a second name
        self.theorems: dict[str, tuple[str, str]] = {}  # environment -> title and counter ("" without a number)
        self.appendix = False
        self.scope = _Scope()
        self.groups: list[tuple[str, _Scope]] = []  # "{", "cell", "row" or the name of an environment, and what its end brings back
        self.later: list[tuple[int, int, Callable[[], None]]] = []  # what happens at an offset where no token stands
        self.order = itertools.count()
        self.formulas = {span[0]: span for span in math_spans(self.text)}
        self.closings = {env.body_start: (env.body_end, env.end) for env in environments(self.text)}
        self.notes: dict[int, Counted] = {}  # the group of a footnote -> the note
        self.waiting: list[Label] = []  # the labels of the row that is being read
        self.inner = False  # there is a formula of its own in that row
        texts = self.text, paper.main
        self.packages = {name.strip() for text in texts for found in _PACKAGES.finditer(text) for name in found[1].split(",")}
        self.packages |= {name for name, needed in _NEEDS.items() if any(map(needed.search, texts))}
        self.packages |= {"caption" for name in self.packages if "caption" in name or name in ("subfig", "floatrow")}
        self.captions: set[str] = set()  # of the float that is being read: "title", "above" and "below" for parts before and behind it
        self.behind = 0  # where the caption of an algorithm ends
        self.series: dict[str, int] = {}  # a named series of lists -> its last number, for resume
        self.styles: dict[str, dict[str, str]] = {}  # the same -> its forms, for resume*
        self.around_list = ""  # the environment the next list is begun in by its command: LaTeX goes on with it by that name
        self.anchors: dict[str, str] = {}  # link target -> label
        self.skip = 0  # where an argument ends that LaTeX does not carry out here
        self.passed: set[int] = set()  # braces that are no group
        self.branches: list[tuple[_State, list[_Scope]]] = []  # of each open condition: the state before it, and how each branch ended
        self.chapters = "chapters" in self.packages
        if self.chapters:
            self.values |= {"chapter": 0, "secnumdepth": 2}
            self.children["chapter"] = list(_IN_CHAPTERS)
            self.formats |= {"the" + counter: "\\refinchapter\\arabic{" + counter + "}" for counter in _IN_CHAPTERS if counter != "footnote"}
            self.formats |= {"thesection": "\\thechapter.\\arabic{section}", "refinchapter": ""}
            if "chinese chapters" in self.packages:
                self.formats |= {"refchapter": "\\chinese{chapter}", "atchapter": "第\0章"}
        if (within := _ALGORITHMS_WITHIN.search(texts[1])) is not None:
            self.children.setdefault(within[1], []).append("algorithm")
            self.formats["thealgorithm"] = f"\\the{within[1]}.\\arabic{{algorithm}}"
        if "subfigure" in self.packages:
            self.formats |= {"thesubfigure": "(\\alph{subfigure})", "thesubtable": "(\\alph{subtable})"}
        self.silent = {*silent, *(name for text in texts for name in _REGISTERS.findall(text))}
        self.shapes: dict[str, str] = {}  # the commands of the main file that count nothing -> their arguments, in which something may be counted
        self.labelling: set[str] = set()  # those that surely set what a label shows
        bodies: dict[str, str] = {}
        for own in definitions(paper.main):
            bodies[own.name] = bodies.get(own.name, "") + own.body + (own.default or "") + "\\unknown " * own.foreign
            self.shapes[own.name] = "m" * own.args if own.default is None else "o" + "m" * (own.args - 1)
        self.counting = set(bodies)  # those that may count something
        while found := {name for name in self.counting if self.harmless(bodies[name])}:
            self.counting -= found
        while found := {name for name in self.counting - self.labelling if _LABELLING.search(bodies[name]) or self.labelling & set(_WORD.findall(bodies[name]))}:
            self.labelling |= found
        self.read_front(paper.front)

    def read_front(self, text: str) -> None:
        """How the main file counts: what it sets before its first section, but not in a group or in a condition nobody can decide."""
        depth = 0
        for found in _TOKEN.finditer(text):
            at, token, name = found.start(), found[0], found[1]
            if token in ("{", "}"):
                depth += 1 if token == "{" else -1
            elif PRIVATE.match(token):
                item = self.paper.source.store.item(token)
                depth += {"if": 1, "fi": -1}.get(item.words, 0) if item.kind == "condition" else 0
                if item.kind == "definition" and not depth:
                    self.private(at, token)
            elif name in _SETTINGS and not depth and (given := read_arguments(text, found.end(), _COMMANDS[name][0])) is not None:
                _COMMANDS[name][1](self, at, given[1], name, *given[0])
        self.edits.clear()

    def run(self) -> None:
        for found in _TOKEN.finditer(self.text):
            at, token, name = found.start(), found[0], found[1]
            while self.later and self.later[0][0] <= at:
                heapq.heappop(self.later)[2]()
            if name is not None:
                if (command := _COMMANDS.get(name)) is not None:
                    if at < self.skip and command[1] is not _Walk.styled:
                        continue
                    if (given := read_arguments(self.text, found.end(), command[0])) is not None:
                        command[1](self, at, given[1], name, *given[0])
                elif name[:3] == "the" and name[3:] in self.values:
                    end = skip_space(self.text, found.end(), newlines=False)
                    definer = _DEFINED.search(self.text, max(0, at - 9), at)
                    if definer is None:
                        self.edits.append((at, end, self.shown(token)))
                    elif (body := read_group(self.text, end)) is not None:  # pandoc reads it as well
                        if definer[1]:
                            self.everywhere(name, body[0])
                        else:
                            self.scope = self.scope._replace(formats={**self.scope.formats, name: body[0]})
                elif at < self.skip or self.scope.math or self.scope.float == "algorithm":
                    continue
                elif self.counts_nothing(self.text, name, found.end()):
                    self.options(found.end())
                elif self.scope.caption is None or self.scope.thing is not self.scope.caption or name in self.labelling or re.search("sub|cap", name) or self.given(found.end()):  # it may count something
                    self.scope = self.scope._replace(thing=None, named=None)  # but a float is counted once, by its caption
            elif at < self.skip or at in self.passed:
                continue
            elif token == "{":
                self.groups.append(("{", self.scope))
                if at in self.notes:
                    note = self.notes.pop(at)
                    self.scope = self.scope._replace(thing=note, named=note)
            elif token == "}":
                self.leave("{")
            elif token in ("&", "\\\\"):
                self.cell()
                self.options(found.end())
            elif at in self.formulas:
                self.formula(*self.formulas[at])
            elif PRIVATE.match(token):
                self.private(at, token)
        while self.later:
            heapq.heappop(self.later)[2]()
        self.paper.theorems |= self.theorems.keys()
        self.paper.edit(self.edits)

    def counts_nothing(self, text: str, name: str, end: int) -> bool:
        r"""Whether it is known of ``\\name``, whose arguments start at ``end``, and of what stands in them."""
        if name not in self.shapes or not self.is_silent(name):
            return self.is_silent(name)
        given = read_arguments(text, end, self.shapes[name])
        return given is not None and all(self.harmless(argument.text) for argument in given[0] if argument is not None)

    def given(self, end: int) -> bool:
        """Whether something is counted in the arguments at ``end`` of a command nobody knows."""
        i = read_arguments(self.text, end, "*o")[1]  # type: ignore[index]
        while (group := read_group(self.text, i)) is not None:
            if _LABELLING.search(group[0]):
                return True
            i = group[1]
        return False

    def is_silent(self, name: str) -> bool:
        return name not in self.counting and (name in self.shapes or name in self.silent or _SILENT_NAMES.fullmatch(name) is not None)

    def harmless(self, text: str) -> bool:
        return all(name in _NO_LABEL or name[:2] == "if" or name in ("else", "or", "fi") or (name not in _COMMANDS and self.is_silent(name)) for name in _WORD.findall(_FORMULAS.sub("", text)))

    # ---- groups

    def leave(self, kind: str) -> None:
        """End the innermost group of ``kind`` and all inside it."""
        if any(group[0] == kind for group in self.groups):
            while True:
                group, self.scope = self.groups.pop()
                if group == kind:
                    return

    def cell(self, *_: object) -> None:
        """A cell of a table and a row of a formula are groups."""
        if self.groups and self.groups[-1][0] in ("cell", "line"):
            self.scope = self.groups[-1][1]

    def stack(self, _at: int, _end: int, _: str, *arguments: Argument | None) -> None:
        r"""So are the lines of ``\shortstack``."""
        self.after(arguments[-1].start + 1, lambda: self.groups.append(("line", self.scope)))  # type: ignore[union-attr]

    def line(self, *_: object) -> None:
        r"""A ``\\`` that ends no row (:func:`~orange_core.papers.wordtables.line_ends`)."""
        if self.groups and self.groups[-1][0] == "line":
            self.scope = self.groups[-1][1]

    def after(self, offset: int, action: Callable[[], None]) -> None:
        heapq.heappush(self.later, (offset, next(self.order), action))

    def box(self, end: int) -> None:
        """A group from here to ``end``, which no brace shows."""
        self.groups.append(("box", self.scope))
        self.after(end, partial(self.leave, "box"))

    def options(self, at: int) -> None:
        r"""``[width=\\figw]``, ``\\begin{theorem}[Error of \\ours]``: settings, or words LaTeX sets in a box, unless they count: then they are text."""
        found = read_arguments(self.text, at, "*oo")
        if not self.scope.math and found is not None and any(found[0][1:]) and not _LABELLING.search(self.text, at, found[1]):
            self.box(found[1])

    def private(self, at: int, char: str) -> None:
        item = self.paper.source.store.item(char)
        if item.kind == "group":  # of an environment of the author's own
            if item.words == "begin":
                self.groups.append(("own", self.scope))
            else:
                self.leave("own")
            self.gone(at, at + 1)
        elif item.kind == "condition":
            {"if": self.branch, "else": self.other_branch, "fi": self.branches_end}[item.words]()
            self.gone(at, at + 1)
        elif item.kind == "list of":
            self.around_list = item.words
            self.gone(at, at + 1)
        elif item.kind == "definition" and (found := definition_at(item.source.text, 0)) is not None and not found.foreign:
            self.scope = self.scope._replace(formats={**self.scope.formats, found.name: found.body})
            if found.name in self.formats or found.name[3:] in self.values:
                self.gone(at, at + 1)

    def gone(self, start: int, end: int) -> None:
        self.edits.append((start, end, ""))

    def mark(self, at: int, thing: Counted) -> None:
        self.edits.append((at, at, self.paper.mark(thing)))

    # ---- conditions nobody could decide: both branches stay in the text, LaTeX takes one of them

    def state(self) -> _State:
        children = {parent: list(children) for parent, children in self.children.items()}
        return _State(dict(self.values), dict(self.formats), children, set(self.captions), dict(self.series), self.scope._replace(formats=dict(self.scope.formats)))

    def branch(self) -> None:
        self.branches.append((self.state(), []))

    def other_branch(self) -> None:
        """The next branch starts from what was before the first one."""
        if self.branches:
            before, ends = self.branches[-1]
            ends.append(self.scope)
            self.values, self.formats, self.children, self.captions, self.series, self.scope = before
            self.branches[-1] = self.state(), ends

    def branches_end(self) -> None:
        """What was counted last is known behind them only when it is the same whichever LaTeX takes."""
        if self.branches:
            before, ends = self.branches.pop()
            thing, named = self.scope.thing, self.scope.named
            for other in ends or [before.scope]:  # without \else LaTeX may take none
                if thing is None or other.thing is None or (thing.kind, thing.number) != (other.thing.kind, other.thing.number):
                    thing = None
                named = named if named is other.named else None
            self.scope = self.scope._replace(thing=thing, named=named)

    # ---- counters and what they print

    def real(self, counter: str) -> str:
        return self.same.get(counter, counter)

    def count(self, kind: str, counter: str, name: str = "") -> Counted:
        """One more: the thing that has this number."""
        self.step(counter)
        return self.now(kind, counter, name)

    def now(self, kind: str, counter: str, name: str = "") -> Counted:
        return Counted(kind, self.shown(self.form("ref" + counter)), self.shown(self.printed(counter)), name=name)

    def below(self, counter: str) -> set[str]:
        """The counters that start again with this one."""
        found, new = {counter}, [counter]
        while new:
            children = found.symmetric_difference(found.union(self.children.get(new.pop(), ())))
            found |= children
            new += children
        return found - {counter}

    def step(self, counter: str) -> None:
        real = self.real(counter)
        self.values[real] = self.values.get(real, 0) + 1
        self.values.update(dict.fromkeys(self.below(real), 0))
        if real == "chapter":
            self.formats["refinchapter"] = "\\thechapter."

    def printed(self, counter: str) -> str:
        r"""``\thetable``. A name with a digit is no command: what it would stand for."""
        return "\\the" + counter if counter.isalpha() else self.form("the" + counter)

    def form(self, name: str) -> str:
        r"""What ``\thetable`` and the like are defined as; ``\reftable`` is what a reference prints."""
        own = self.printed(name[3:]) if name[:3] == "ref" else "\\arabic{" + name.removeprefix("the") + "}"
        return self.scope.formats.get(name, self.formats.get(name, own))

    def unfolded(self, text: str, around: tuple[str, ...] = (), done: dict[str, str] | None = None) -> str:
        r"""``text`` with ``\thetable`` and the like as they are defined here: only ``\arabic{..}`` and its kin are left. A form
        without an end stays."""
        done = {} if done is None else done

        def one(found: re.Match[str]) -> str:
            name = found[1]
            if name in around:  # counters that name each other; LaTeX has no answer either
                return ""
            if len(around) == _DEEPEST or not (name[3:] in self.values or name in self.scope.formats or name in self.formats):
                return found[0]
            if name not in done:
                done[name] = self.unfolded(self.form(name), (*around, name), done)
            return done[name] if len(done[name]) <= _LONGEST else found[0]

        return _FORM.sub(one, text)

    def shown(self, text: str) -> str:
        """``text`` with the numbers of this place."""
        return _STYLED.sub(lambda m: counted(m[1], self.values[self.real(name)]) if (name := m[2].strip()) in self.values else m[0], self.unfolded(text))

    def everywhere(self, name: str, body: str | None) -> None:
        r"""A definition that LaTeX makes with ``\gdef``: no group ends it. ``None``: there is none any more."""
        for formats in (self.formats, self.scope.formats, *(scope.formats for _, scope in self.groups)):
            formats.pop(name, None)
        if body is not None:
            self.formats[name] = body

    def whole(self, text: str) -> int | None:
        r"""The number ``text`` is, also ``\value{section}``, ``\thesection`` and the sums of ``\numexpr``."""
        text = self.shown(re.sub(r"\\value(?=\s*\{)", r"\\arabic", text))
        text = re.sub(r"\\(?:numexpr|relax)(?![A-Za-z])|\s", "", text)
        return sum(map(int, re.findall(r"[+-]?\d+", text))) if re.fullmatch(r"[+-]?\d{1,10}(?:[+-]\d{1,10})*", text) else None

    def set_counter(self, at: int, end: int, command: str, name: Argument, number: Argument) -> None:
        counter, value = name.text.strip(), self.whole(number.text)
        if counter in self.values and value is not None:
            self.values[self.real(counter)] = value + (self.values[self.real(counter)] if command == "addtocounter" else 0)
            if counter != "footnote":  # Word counts the notes itself, so this one stays and is reported
                self.gone(at, end)

    def step_counter(self, at: int, end: int, command: str, name: Argument) -> None:
        counter = name.text.strip()
        self.values.setdefault(counter, 0)
        self.step(counter)
        if command == "refstepcounter":
            kind = counter if counter in ("figure", "table", "equation", "algorithm") else self.section(counter) if counter in SECTIONS else ""
            title = "" if kind else next((title for title, own in self.theorems.values() if own == counter), "")
            self.scope = self.scope._replace(thing=self.now("theorem" if title else kind, counter, title))
        self.gone(at, end)

    def new_counter(self, at: int, end: int, _: str, name: Argument, parent: Argument | None) -> None:
        self.values[name.text.strip()] = 0
        self.formats.pop("ref" + name.text.strip(), None)
        if parent:
            self.children.setdefault(self.real(parent.text.strip()), []).append(name.text.strip())
        self.gone(at, end)

    def new_alias(self, at: int, end: int, _: str, name: Argument, other: Argument) -> None:
        self.alias(name.text.strip(), other.text.strip())
        self.gone(at, end)

    def label_format(self, at: int, end: int, _: str, name: Argument, form: Argument) -> None:
        counter = name.text.strip()
        self.everywhere("ref" + counter, form.text.replace("#1", self.printed(counter)))
        self.gone(at, end)

    def alias_form(self, at: int, end: int, _: str, name: Argument) -> None:
        if (counter := name.text.strip()) in self.same:
            self.everywhere("the" + counter, self.form("the" + self.same[counter]))
        self.gone(at, end)

    def alias(self, counter: str, other: str) -> None:
        self.values.setdefault(other, 0)
        if counter != self.real(other):
            self.values[counter] = 0  # known; the number is that of the other
            self.same[counter] = self.real(other)
            self.everywhere("the" + counter, self.form("the" + other))

    def within(self, at: int, end: int, command: str, star: Argument | None, style: Argument | None, inner: Argument, outer: Argument) -> None:
        child, parent = inner.text.strip(), outer.text.strip()
        self.values.setdefault(child, 0)
        self.values.setdefault(parent, 0)
        siblings = self.children.setdefault(self.real(parent), [])
        if self.real(child) in siblings:
            siblings.remove(self.real(child))
        if command != "counterwithout":
            siblings.append(self.real(child))
        if star is None:
            front = "" if command == "counterwithout" else self.printed(parent) + "."
            self.everywhere("the" + child, front + (style.text.strip() if style else "\\arabic") + "{" + child + "}")
        self.gone(at, end)

    def styled(self, at: int, end: int, style: str, name: Argument) -> None:
        if (counter := name.text.strip()) in self.values:
            self.edits.append((at, end, counted(style, self.values[self.real(counter)])))

    # ---- labels

    def label(self, at: int, end: int, _: str, _kind: Argument | None, name: Argument) -> None:
        if _LABEL.fullmatch(words := self.shown(name.text)) is None:
            return
        label = self.new_label(words)
        self.edits.append((at, end, "\\label{" + label.anchor + "}"))
        if self.scope.display:
            self.waiting.append(label)
        else:
            self.own(label)
        if self.scope.float == "algorithm" and "numbered lines" in self.packages:
            if self.text[self.behind : at].strip():  # it names a line, which Word does not number
                label.thing = None
            else:
                self.behind = max(self.behind, end)

    def new_label(self, text: str) -> Label:
        """Two names are two link targets, also when only a space or a bracket keeps them apart, which cannot stand there."""
        name = label_name(text)
        plain = anchor = re.sub(r"[ \[\]]", "_", name)
        for n in itertools.count(len(self.anchors)):
            if self.anchors.setdefault(anchor, name) == name:
                break
            anchor = f"{plain}_{n}"
        label = self.paper.labels[name] = Label(anchor)  # LaTeX takes the last one of a name
        return label

    def own(self, label: Label) -> None:
        label.thing, label.named = self.scope.thing, self.scope.named

    # ---- headings and theorems

    def section(self, name: str) -> str:
        return "appendix" if self.appendix else "chapter" if name == "chapter" else "section"

    def matter(self, at: int, end: int, name: str) -> None:
        self.scope = self.scope._replace(main_matter=name == "mainmatter")
        self.gone(at, end)

    def start_appendix(self, at: int, end: int, _: str) -> None:
        self.appendix = True
        highest, below = ("chapter", "section") if self.chapters else ("section", "subsection")
        self.values |= {highest: 0, below: 0}
        self.formats["refinchapter"] = ""
        if self.around(highest):  # that of ctex ends here
            self.everywhere("ref" + highest, None)
            self.everywhere("at" + highest, None)
        self.everywhere("the" + highest, "\\Alph{" + highest + "}")
        self.gone(at, end)

    def ctex(self, _at: int, _end: int, _: str, settings: Argument) -> None:
        r"""``\ctexset{section={number=\chinese{section},name={第,节}}}``, also as ``section/number=``: how the headings of ctex are numbered."""
        for key, value in read_options(settings.text).items():
            level, _, option = key.partition("/")
            for name, words in ({option: value} if option else read_options(value)).items():
                if level in SECTIONS and name in ("number", "name"):
                    number = {"ref" + level: words, "at" + level: self.around(level) or "\0"}
                    own = number if name == "number" else {"at" + level: "\0".join([*words.split(","), ""][:2])}
                    self.scope = self.scope._replace(formats=self.scope.formats | own)

    def around(self, level: str) -> str:
        """What ctex prints around the number of a heading, which is a zero in it; ``""``: it is not one of ctex."""
        return self.scope.formats.get("at" + level, self.formats.get("at" + level, ""))

    def not_here(self, argument: Argument | None) -> None:
        """LaTeX prints it elsewhere: what the short title of a heading or the columns of a table count does not count here."""
        if argument is not None:
            self.after(argument.start, lambda: setattr(self, "skip", argument.end))

    def for_bookmarks(self, _at: int, _end: int, _: str, _printed: Argument, plain: Argument) -> None:
        self.not_here(plain)

    def heading(self, at: int, end: int, name: str, star: Argument | None, short: Argument | None, title: Argument) -> None:
        self.not_here(short)
        heading = Counted("" if name == "part" else self.section(name))
        if star is None and SECTIONS.get(name, 0) <= self.values["secnumdepth"] and (self.scope.main_matter or name != "chapter"):
            heading = self.count(heading.kind, name)
            if around := self.around(name):
                heading.shown = around.replace("\0", heading.number)
            self.scope = self.scope._replace(thing=heading)
        if name != "part":  # it stays as it is: only its labels need its number
            self.scope = self.scope._replace(named=heading)
            self.mark(title.start + 1, heading)

    def new_theorem(
        self, at: int, end: int, _: str, star: Argument | None, name: Argument, shared: Argument | None, title: Argument, parent: Argument | None
    ) -> None:  # fmt: skip
        env = name.text.strip()
        counter = "" if star else shared.text.strip() if shared else env
        if counter:
            self.alias(env, counter)
        self.theorems[env] = title.text, env if counter and self.thmtools else counter  # which makes the form of the counter its own
        if parent and counter == env:
            outer = parent.text.strip()
            self.values.setdefault(outer, 0)
            self.children.setdefault(self.real(outer), []).append(env)
            self.everywhere("the" + env, self.printed(outer) + ".\\arabic{" + env + "}")
        self.gone(at, end)

    def theorem(self, at: int, name: str, end: int) -> None:
        if name not in self.theorems:
            self.theorems[name] = t(f"papers.word.theorem.{name}", self.paper.language), name
            self.paper.issue(at, "theorem_of_template", token=name)
        title, counter = self.theorems[name]
        found = read_arguments(self.text, end, "o")
        assert found is not None
        theorem = self.count("theorem", counter, title) if counter else Counted("theorem", name=title)
        self.scope = self.scope._replace(thing=theorem if counter or self.thmtools else self.scope.thing, named=theorem)
        self.mark(found[1], theorem)

    @property
    def thmtools(self) -> bool:
        return not self.packages.isdisjoint({"thmtools", "thm-restate"})

    # ---- environments

    def begin(self, at: int, end: int, _: str, environment: Argument) -> None:
        name, begun = environment.text.strip(), end
        if name == "document":
            return
        if name == "restatable" and (found := read_arguments(self.text, end, "omm")) and (closing := self.closings.get(end)):
            note, theorem, _name = found[0]  # \begin{restatable}[note]{theorem}{name}
            name, end = theorem.text.strip(), found[1]
            self.edits += [(at, end, "\\begin{" + name + "}" + (self.text[note.start : note.end] if note else "")), (*closing, "\\end{" + name + "}")]
        self.groups.append((environment.text.strip(), self.scope))
        kind = name.removesuffix("*")
        if name in self.theorems or name in _THEOREMS:
            self.theorem(at, name, end)
        elif name in FLOATS or name in ALGORITHMS:
            place, self.behind = read_arguments(self.text, end, "o")  # type: ignore[misc]
            self.float(FLOATS.get(name, "algorithm"), here=place[0] is not None and "H" in place[0].text)
        elif name in SUBFLOATS:
            self.part()
        elif name in LONGTABLES:  # it takes a number where it starts, with a caption or without
            table = self.count("table", "table") if name == "longtable" else None
            self.scope = self.scope._replace(float="longtable", thing=table, caption=table)
        elif kind == "enumerate":
            self.enumeration(name, end)
        elif name == "list" and (found := read_arguments(self.text, end, "mm")) is not None:
            self.list_of_its_own(*found[0])  # type: ignore[arg-type]
        elif name in LISTS:
            self.scope = self.scope._replace(list="", bullet=None)
        elif kind == "algorithmic":  # a label in there names a line, which Word does not number
            self.scope = self.scope._replace(thing=None)
        elif name == "subequations":
            self.subequations()
        elif (kind in NUMBERED_MATH or kind == "displaymath") and (closing := self.closings.get(end)) is not None:
            self.display(kind, name != kind or kind == "displaymath", end, closing[0])
        elif kind == "lstlisting":
            self.listing(at, end)
        elif name in ("appendix", "appendices"):
            self.start_appendix(end, end, name)
        elif name == "threeparttable" and not self.scope.part:
            self.further_float()
        elif kind not in _PLAIN and name not in TABLES:
            self.scope = self.scope._replace(thing=None, named=None, list="", bullet=None)
        if name in TABLES:
            self.not_here(column_argument(self.text, name, end))
            self.groups.append(("cell", self.scope))
        self.options(begun)

    def end(self, at: int, end: int, _: str, environment: Argument) -> None:
        name, scope, ended = environment.text.strip(), self.scope, None
        if name.removesuffix("*") == "enumerate" and scope.list:
            ended = self.values[self.real(scope.list)], scope.again or {form: self.form(form) for form in ("label" + scope.list, "the" + scope.list, "ref" + scope.list)}
        elif name == "subequations":
            self.values["equation"] = self.values["parentequation"]
            if "cleveref" in self.packages:  # so that one in another sets the equations back to 0
                self.values["parentequation"] = 0
        elif name in FLOATS and "above" in self.captions and "title" not in self.captions and "subfig" in self.packages:  # without a caption of its own it takes no number
            self.values[FLOATS[name]] -= 1
        self.leave(name)
        if ended is not None:
            self.series.update(dict.fromkeys(scope.series, ended[0]))
            if self.groups and scope.resumed != name + scope.list:  # \enumerate .. \endenumerate is no group: known behind the one around it
                around, before = self.groups[-1]
                self.groups[-1] = around, before._replace(lists={**before.lists, scope.resumed: ended})
            else:
                self.scope = self.scope._replace(lists={**self.scope.lists, scope.resumed: ended})

    def listing(self, at: int, end: int) -> None:
        """The caption and the label of a listing are among its options."""
        found = read_arguments(self.text, end, "o")
        assert found is not None
        options, self.skip = read_options(found[0][0].text) if found[0][0] else {}, max(self.skip, found[1])
        above = ""
        if "caption" in options:
            title = self.shown(re.sub(r"^\s*\[[^\]]*\]", "", options["caption"]))
            listing = self.count("listing", "lstlisting")
            listing.title = title
            self.scope = self.scope._replace(thing=listing, named=listing)
            above = "\\par " + t("papers.word.caption.listing", self.paper.language, n=listing.shown) + title + "\n"
        if _LABEL.fullmatch(options.get("label", "")):
            label = self.new_label(options["label"])
            self.own(label)
            above = "\\label{" + label.anchor + "}" + above
        self.edits.append((at, at, above))

    # ---- floats and captions

    def float(self, kind: str, *, here: bool = False) -> None:
        """The package caption lets a label before the caption have no number: LaTeX prints ``??``. Without the package it
        has that of the section, like any label before a number; only algorithm2e counts where the algorithm starts, and one
        that stays ``here`` (``[H]``) is no float for the package caption."""
        self.captions = set()
        kind = kind if kind in ("figure", "table", "algorithm") else ""
        own = kind == "algorithm" and "algorithm2e" in self.packages
        early = self.count(kind, "algocfline") if own else self.scope.thing
        self.scope = self.scope._replace(float=kind, part=False, caption=None, thing=None if "caption" in self.packages and not (own and here) else early)

    def part(self) -> None:
        if self.scope.float and not self.scope.part:
            self.count_float(part=True)
            self.scope = self.scope._replace(part=True, thing=None)

    def count_float(self, *, part: bool) -> None:
        """A float takes its number with the first caption, its own or that of a part of it. A second caption, or a part behind
        a caption that had parts above it, belongs to a further one."""
        seen = self.captions
        if not seen or ("title" in seen and (not part or "above" in seen)):
            seen.clear()
            self.step(self.scope.float)
        seen.add("title" if not part else "below" if "title" in seen else "above")

    def titled(self) -> Counted:
        """What the caption at this place belongs to."""
        kind = self.scope.float
        if self.scope.part:
            caption = self.count(kind, "sub" + kind)
            caption.part = caption.shown.strip("()")
            caption.shown = caption.shown if caption.shown.startswith("(") else f"({caption.shown})"
        elif kind == "longtable" and self.scope.thing is not None:
            caption = replace(self.scope.thing, missing={})  # one number, and a title for each
        else:
            self.count_float(part=False)
            caption = self.now(kind, kind)
        self.scope = self.scope._replace(thing=caption, named=caption, caption=caption)
        return caption

    def caption(self, at: int, end: int, name: str, star: Argument | None, short: Argument | None, title: Argument) -> None:
        self.not_here(short)
        if name == "subcaption":
            self.part()
        if self.scope.float and star is None and (self.scope.float != "longtable" or self.scope.thing is not None):
            self.mark(title.start + 1, self.titled())
            self.behind = end

    def caption_of(self, at: int, end: int, name: str, star: Argument | None, kind: Argument, short: Argument | None, title: Argument) -> None:
        thing = self.scope.thing
        self.float(kind.text.strip())
        if star:  # it has no number
            self.scope = self.scope._replace(thing=thing)
        self.caption(at, end, name, star, short, title)

    def caption_setup(self, _at: int, _end: int, _: str, only_for: Argument | None, options: Argument) -> None:
        given = read_options(options.text)
        if only_for is None and (kind := given.get("type") or given.get("type*")):
            self.float(kind)

    def phantom(self, at: int, end: int, name: str) -> None:
        """A number without a title: the picture shows it."""
        if self.scope.float:
            if name == "phantomsubcaption":
                self.part()
            self.titled()
            self.gone(at, end)

    def further_float(self) -> None:
        """A ``threeparttable`` begins one for the package caption, wherever it stands: the next title or part counts it."""
        if "caption" in self.packages:
            self.captions = set()

    def continued(self, at: int, end: int, _: str, star: Argument | None) -> None:
        self.captions = set() if star else {"continued"}
        self.gone(at, end)

    def part_command(self, _at: int, end: int, name: str, *arguments: Argument | None) -> None:
        r"""``\subfloat[caption]{picture}`` and its kin."""
        if self.scope.float:
            before, thing = dict(self.values), self.scope.thing
            if "\\begin{threeparttable}" in arguments[-1].text:  # type: ignore[union-attr]
                self.further_float()
            self.box(end)
            self.part()
            caption, picture = subfloat_title(name, arguments), arguments[-1]
            if name != "subcaptionbox" or arguments[0] is None:
                part = self.titled()
                if caption is not None:
                    self.mark(caption.start + 1, part)
                elif "subcaption" in self.packages:  # LaTeX counts it and prints no letter; subfig lets a label name it all the same
                    self.scope = self.scope._replace(thing=None)
            wide = name == "subcaptionbox" and arguments[3] is not None  # one with a width: its title is counted first
            if name == "subcaptionbox":  # a label belongs into its title; in a wide box one has no number at all
                inside = None if wide else thing
                self.after(picture.start, lambda: setattr(self, "scope", self.scope._replace(thing=inside)))  # type: ignore[union-attr]
            if "subfig" not in self.packages and not wide:  # the title is counted behind the picture or table, and what starts again with it starts there
                counted = {c: self.values.get(c, 0) for c in (self.scope.float, "sub" + self.scope.float)}
                again = dict.fromkeys((c for counter, n in counted.items() if n != before.get(counter) for c in self.below(counter)), 0) | counted
                self.after(picture.start, lambda: self.values.update(before))  # type: ignore[union-attr]
                self.after(end, lambda: self.values.update(again))

    def footnote(self, _at: int, _end: int, name: str, number: Argument | None, text: Argument | None = None) -> None:
        if number is None and name != "footnotetext":
            self.step("footnote")
        if text is not None:  # its number is the one Word gives it: see _references
            self.notes[text.start] = Counted("footnote")
            self.mark(text.start + 1, self.notes[text.start])

    # ---- lists

    def enumeration(self, name: str, end: int) -> None:
        r"""``\begin{enumerate}``: the package enumitem puts what ``label=`` and ``ref=`` say in place of the forms of the counter."""
        found = read_arguments(self.text, end, "o")
        options = read_options(found[0][0].text) if found and found[0][0] else {}
        depth = self.scope.depth + 1
        counter = _ENUMS[min(depth, 4) - 1]
        label, the, ref = "label" + counter, "the" + counter, "ref" + counter

        def form(text: str) -> str:  # \theenumi in it is the one from before the list
            return re.sub(r"\\" + the + r"(?![A-Za-z])", lambda _: self.unfolded("\\" + the), re.sub(STYLE + r"\*", lambda m: m[0][:-1] + "{" + counter + "}", text))

        resumed, self.around_list = (self.around_list or name) + counter, ""
        series = options.get("resume") or options.get("resume*") or ""
        before = (self.series.get(series, 0), self.styles.get(series, {})) if series else self.scope.lists.get(resumed, (0, {}))
        forms = self.scope.formats | (before[1] if "resume*" in options else {})
        own, letter = options.get("label"), None
        only_label = self.packages & {"enumerate", "enumitem"} == {"enumerate"}  # that package leaves a reference without what is around the number
        short = next(iter(options), "")
        if "label*" in options:
            around = self.scope.list or (_ENUMS[min(depth, 5) - 2] if depth > 1 else "")  # also around an itemize
            own = (self.unfolded("\\label" + around) if around else "") + options["label*"]
        elif own is None and not options.get(short):
            styles = {"A": "Alph", "a": "alph", "I": "Roman", "i": "roman", "1": "arabic"}
            letters = [m for m in _SHORT_LABEL.finditer(short) if m[0] in styles]
            letter = letters[-only_label] if letters else None
            own = None if letter is None else short[: letter.start()] + "\\" + styles[letter[0]] + "*" + short[letter.end() :]
        if letter is not None and only_label:
            number = _SHORT_LABEL.sub(lambda m: "\\" + the + "{}" * short[m.end() : m.end() + 1].isalpha() if m[0] in styles else m[0], short)
            forms |= {label: number, the: form("\\" + styles[letter[0]] + "*")}
        elif own is not None:
            forms |= {label: form(own), the: "\\" + label, ref: "\\" + the}
        elif "enumitem" in self.packages and "resume*" not in options:  # a \theenumi defined in the list comes too late for its label, and only for that
            forms[label] = self.unfolded("\\" + label)
        if "ref" in options:
            forms |= {the: form(options["ref"]), ref: "\\" + the}
        if "series" in options:
            self.styles[options["series"]] = {name: forms[name] for name in (label, the, ref) if name in forms}
        start = self.whole(options.get("start", "1"))
        last = next((name for name in reversed(options) if name in ("start", "resume")), "start" if "start" in options or "resume*" not in options else "")
        self.values[counter] = before[0] if last != "start" else 0 if start is None else start - 1
        if start is None and found and found[0][0]:
            self.paper.issue(found[0][0].start, "command_skipped", token="start=" + options["start"])
        names = tuple(filter(None, (series, options.get("series"))))
        again = before[1] if "resume*" in options and not series else {}
        self.scope = self.scope._replace(formats=forms, list=counter, depth=depth, series=names, resumed=resumed, again=again)

    def list_of_its_own(self, label: Argument, settings: Argument) -> None:
        r"""``\begin{list}{label}{settings}``; ``\usecounter`` among the settings says what its items count."""
        counter = next((call.args[0].text.strip() for call in calls(settings.text, {"usecounter": "m"})), "")
        if counter:
            self.values.setdefault(counter, 0)
            self.values[self.real(counter)] = 0
        self.scope = self.scope._replace(list=counter, bullet=label.text, formats=self.scope.formats | {"label" + counter: label.text})
        self.skip = max(self.skip, label.end)
        self.passed |= {settings.start, settings.end - 1}  # what the settings define stays for the whole list

    def item(self, at: int, end: int, _: str, own: Argument | None) -> None:
        counter, bullet = self.scope.list, self.scope.bullet
        if own is not None:  # LaTeX does not count it, and sets the label in a box
            self.box(end)
        elif counter:
            thing = self.count("item", counter)
            label = self.unfolded("\\label" + counter)
            thing.shown, thing.form, thing.n = self.shown(label), label.replace("{" + counter + "}", "*"), self.values[self.real(counter)]
            self.scope = self.scope._replace(thing=thing)
            self.mark(at + len("\\item"), thing)
        elif bullet is not None:
            self.mark(at + len("\\item"), Counted("", shown=self.shown(bullet)))
            if "stepcounter" in bullet:
                self.scope = self.scope._replace(thing=None)

    # ---- formulas

    def subequations(self) -> None:
        whole = self.count("equation", "equation")
        self.values["parentequation"], self.values["equation"] = self.values["equation"], 0
        forms = {**self.scope.formats, "theparentequation": whole.shown, "theequation": whole.shown + "\\alph{equation}"}
        self.scope = self.scope._replace(thing=whole, formats=forms)

    def formula(self, start: int, body: int, stop: int, _end: int) -> None:
        """``$..$`` and its kin: a group, which can be a line of its own."""
        self.groups.append(("$", self.scope))
        self.scope = self.scope._replace(math=True)
        if (mark := self.text[start:body]) in ("$$", "\\["):
            self.display("$$" if mark == "$$" else "displaymath", True, body, stop)
        self.after(stop, partial(self.leave, "$"))

    def display(self, kind: str, starred: bool, start: int, end: int) -> None:
        """A formula: each row is counted where it ends."""
        body = self.text[start:end]
        kept, self.waiting = self.waiting, [] if kind in ("equation", "displaymath", "$$", "eqnarray") else self.waiting
        if kind == "equation" and not starred and next(commands(body, {"tag"}), None) is None:  # LaTeX counts it here
            self.scope = self.scope._replace(thing=self.count("equation", "equation"))
        nested = self.scope.display
        self.scope = self.scope._replace(math=True, display=True)
        if kind not in _WITHOUT_ROWS:
            self.groups.append(("cell", self.scope))
        for a, b, _, always, _ in formula_rows(body, kind):
            self.after(start + b, partial(self.row, kind, starred, start + a, start + b, always))
        if kind in ("$$", "eqnarray"):  # not of amsmath: a label that waits does not see them
            self.after(end, lambda: self.waiting.extend(kept))
        if nested:
            self.after(end, lambda: setattr(self, "inner", True))

    def row(self, kind: str, starred: bool, start: int, end: int, always: bool) -> None:
        self.cell()
        row = self.text[start:end]
        tags = list(calls(row, {"tag": "*m"}))
        silent = next(commands(row, {"nonumber", "notag"}), None) is not None or (self.inner and kind not in ("equation", "eqnarray"))
        self.inner = False
        thing, shown = None, ""
        if tags:
            tag = tags[-1].args[1].text
            thing = Counted("equation", self.shown(self.form("refequation").replace("\\theequation", tag)))
            shown = self.shown(tag if tags[-1].args[0] else f"({tag})")
        elif kind == "equation" and not starred:
            thing, shown = self.scope.thing, "(" + self.shown("\\theequation") + ")"
        elif kind == "eqnarray" or (not starred and not silent and (always or row.strip())):
            thing = self.count("equation", "equation")
            shown = f"({thing.shown})"
        if not tags and thing is not None and (silent or starred):  # the label has the number all the same
            self.values["equation"] -= 1
            shown = ""
        if thing is not None:
            self.scope = self.scope._replace(thing=thing)
            thing.shown = shown
            if shown:
                self.paper.counts["equations"] += 1
                self.mark(start, thing)
        if thing is not None or kind not in _KEEPS_LABELS:
            for label in self.waiting:
                self.own(label)
            self.waiting = []


_COMMANDS: dict[str, tuple[str, Callable[..., None]]] = {  # the arguments of each, and what it does
    "begin": ("m", _Walk.begin), "end": ("m", _Walk.end), "label": ("om", _Walk.label), "item": ("o", _Walk.item), "tabularnewline": ("", _Walk.cell), "newline": ("", _Walk.line),
    "appendix": ("", _Walk.start_appendix), **dict.fromkeys(("frontmatter", "mainmatter", "backmatter"), ("", _Walk.matter)),
    "part": ("*om", _Walk.heading), **dict.fromkeys(SECTIONS, ("*om", _Walk.heading)),
    "caption": ("*om", _Walk.caption), "subcaption": ("*om", _Walk.caption), "captionof": ("*mom", _Walk.caption_of), "captionsetup": ("om", _Walk.caption_setup),
    "phantomcaption": ("", _Walk.phantom), "phantomsubcaption": ("", _Walk.phantom), "ContinuedFloat": ("*", _Walk.continued),
    **{name: (shape, _Walk.part_command) for name, shape in SUBFLOAT_COMMANDS.items()},
    **{name: (shape, _Walk.stack) for name, shape in STACKED.items()},
    "footnote": ("om", _Walk.footnote), "tablefootnote": ("om", _Walk.footnote), "footnotetext": ("om", _Walk.footnote), "footnotemark": ("o", _Walk.footnote),
    "texorpdfstring": ("mm", _Walk.for_bookmarks),
    "newtheorem": ("*momo", _Walk.new_theorem), "newcounter": ("mo", _Walk.new_counter),
    "ctexset": ("m", _Walk.ctex), "labelformat": ("mm", _Walk.label_format), "newaliascnt": ("mm", _Walk.new_alias), "aliascntresetthe": ("m", _Walk.alias_form),
    "setcounter": ("mm", _Walk.set_counter), "addtocounter": ("mm", _Walk.set_counter),
    "stepcounter": ("m", _Walk.step_counter), "refstepcounter": ("m", _Walk.step_counter),
    **dict.fromkeys(("numberwithin", "counterwithin", "counterwithout"), ("*omm", _Walk.within)),
    **dict.fromkeys(("arabic", "roman", "Roman", "alph", "Alph", "fnsymbol", "chinese"), ("m", _Walk.styled)),
}  # fmt: skip
_SETTINGS = ("ctexset", "labelformat", "newcounter", "newaliascnt", "aliascntresetthe", "setcounter", "addtocounter", "numberwithin", "counterwithin", "counterwithout")
# commands that are defined only with a package or a class of that name
OF_PACKAGES = {"ctex": ("ctexset",)}
COUNTING = frozenset(_COMMANDS) - {"chapter", "frontmatter", "mainmatter", "backmatter", *itertools.chain(*OF_PACKAGES.values())}  # which an article does not define
