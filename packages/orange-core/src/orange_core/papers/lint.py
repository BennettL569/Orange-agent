r"""``orange lint-numbers``: numbers in the paper body that do not come from the ledger (plan §5.10;
``docs/dev/WRITING.md`` §4).

The body is every section file and every file it ``\input``s, with LaTeX comments stripped. Every
number must be written as ``\ov{key}`` / ``\ovn{key}`` (values of ``orange-values.tex``) unless one of
these rules exempts it.

**Never scanned:** arguments of ``\ov``, ``\ovn``, ``\orangeraw`` (listed separately as numbers the
author asserts by hand), ``[@citekey]`` citations (their keys and locators), cross-reference and
label commands (``\ref``, ``\eqref``, ``\cref``, ``\autoref``, ``\pageref``, ``\label``, ``\tag`` …),
links (``\url``, the target of ``\href``), file arguments (``\input``, ``\includegraphics`` with its
options), ``\todo`` notes (they block the submittable state anyway), layout arguments (``\hspace``,
``\vspace``, ``\setlength``, ``\resizebox``, ``\scalebox``, ``\rule``, ``\multicolumn`` / ``\multirow``
spans, ``\cmidrule`` / ``\cline`` ranges, ``\\[…]``, column specifications of ``tabular`` / ``array``,
float placements, colour specifications, ``\renewcommand{\arraystretch}{…}``), TeX dimensions after
spacing commands and length registers (``\kern2pt``, ``\parindent=0pt``) and penalties
(``\penalty10000``).

**Text mode.** A number is exempt when it is

* a *year*: four digits 1900–2099 (also ``1990s``, ``2019年``);
* a *cross-reference* typed by hand: right after Section / Sec. / § / Chapter / Appendix / Figure /
  Fig. / Table / Tab. / Equation / Eq. / Algorithm / Line / Theorem / Lemma / Corollary /
  Proposition / Definition / Remark / Example / Assumption / Step / Part / Item / Listing / Case /
  Stage / Phase (and plural forms), 图 / 表 / 式 / 公式 / 定理 / 引理 / 推论 / 命题 / 定义 / 算法 /
  附录 / 步骤 / 章 / 节, an ordinal after 第, optionally with ``~``, spaces or an opening
  parenthesis in between, and further numbers of the same list ("Sections 3 and 4", "图 2、3");
* part of a *name*: glued to a preceding Latin letter (``ResNet50``, ``F1``, ``L2``), joined to a word
  by a hyphen (``GPT-4``, ``COVID-19``), or an ordinal / dimension suffix (``1st``, ``3D``);
* an *enumeration label* ``(1)`` … ``(20)``.

Anything else is reported — also quantities glued to a unit or factor (``10x``, ``5k``, ``3GB``),
percentages and numbers inside code listings (``verbatim``, ``lstlisting``, ``\verb``).

**Math mode** (``$…$``, ``\(…\)``, ``\[…\]``, ``equation``, ``align`` … — ``\text{…}`` inside math is text
again) closes the obvious loophole of typing results as formulas: only integers **0–10** and
integers inside sub- and superscripts (``x_{12}``, ``2^{16}``, ``10^{-3}``) are exempt. Every decimal
and every larger integer in math is reported (``$\gamma = 0.99$`` must be ``\orangeraw{0.99}`` or a
ledger value).

``\ov{key}`` with a key that is not in ``orange-values.tex`` is reported as well (``unknown_value_key``),
before the build would stop on it. Each report suggests a key whose value prints as the number when
there is one.

**Strict mode** (``strict=True``; text a language model wrote, ``drafting.check_section``). The
exemptions above were made for the author's own text; a model that is told (or tricked) to hide a
result number must not be able to use them. In strict mode

* a *decimal* is never exempt: the name, suffix and cross-reference exemptions apply to integers only
  ("Step 44.4", "x55.5", "GPT-95.3", "Footnote 95.3", "Section 3.2" are reported; a model writes
  ``\ref``);
* the argument of ``\todo{…}`` is scanned like text (its optional argument is not printed);
* the optional argument of ``itemize`` / ``enumerate`` / ``description`` is scanned (list labels), and
  so are the ``@{…}``, ``!{…}``, ``>{…}``, ``<{…}`` parts of a column specification (``tabular``,
  ``array``, ``\multicolumn`` …), which print in every row;
* numeric characters outside ASCII that the number pattern does not read (superscripts ``⁹⁵``,
  subscripts, circled numbers, fractions, Roman numeral signs) are reported one by one;
* a URL argument that is printed (``\url``, ``\nolinkurl``, ``\path``) and contains a digit is
  reported as a whole;
* a *name* is glued to a letter TeX prints, not to the last letter of a control word: ``\relax95``
  prints "95" (:func:`_printed_letter`);
* an exempt number that prints *glued* to another digit, to a ``.`` and a digit, or to a value that
  prints a number (``\ov``, ``\ovn``, the ``\ref`` family) is reported: ``$9 5$`` and ``$9$.$5$``
  print "95" and "9.5" from two exempt integers, ``Table 95.\ref{x}`` and ``\ov{a}2019`` extend a
  printed number; so is a ``\ref`` / ``\ov`` that directly follows another one (``\ref{a}.\ref{b}``).
  Glue is everything that prints nothing between two digits: braces, ``$``, ``\(``, ``\)``, thin
  spaces (``\,`` ``\!`` ``\:`` ``\;`` ``\>``), white space in math, format characters and combining
  marks, wrappers that print only their argument (:data:`_FONT_GLUE`: ``\mathrm``, ``\ensuremath``,
  ``\underline`` …), commands that print nothing (:data:`_SILENT`: ``\relax``, ``\null``, ``\/`` …; with
  their arguments, :data:`_SILENT_ARGS`: ``\label{…}``, ``\hspace{0pt}``, ``\phantom{…}`` …), spacing
  that may be zero (``\kern0pt``) and null delimiters (``\left.``); a ``,`` joins only in text without a
  space and in math as ``{,}``. Next to an exempt number, a command that is not known to print a
  visible mark that is no digit (:data:`_SEPARATORS`, display environments) counts as hiding
  something and the number is reported (:func:`_kind_of`): a command the tables do not list never
  opens a gap;
* a reference that prints a bare counter value (``\ref``, ``\pageref`` …: :data:`_BARE_REFS`) is
  exempt only after a reference word, like a typed integer ("Accuracy is \ref{x} percent" prints any
  counter value).

Commands that compute or print numbers from TeX state (``\the``, ``\numexpr``, ``\inteval``,
``\setcounter``, every ``\the<counter>`` …) and definitions (``\newcommand`` & co., whose digits print
far from where they are typed) are refused by ``drafting`` before this lint runs
(:data:`NUMBER_COMMANDS`).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from orange_core.papers.model import VALUE_KEY_RE
from orange_core.papers.texscan import LineIndex, read_group, skip_space, strip_comments
from orange_core.papers.values import PaperValue

__all__ = [
    "NUMBER_COMMANDS",
    "NUMBER_COMMAND_PREFIXES",
    "LintFinding",
    "LintReport",
    "RawNumber",
    "lint_files",
    "lint_text",
]

_NUM_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)*")
_YEAR_RE = re.compile(r"(?:19|20)\d\d")
_REF_EN = (
    r"Sections?|Secs?\.|Chapters?|Chaps?\.|Appendix|Appendices|App\.|Figures?|Figs?\.|Tables?|Tabs?\.|"
    r"Equations?|Eqs?\.|Eqns?\.|Algorithms?|Algs?\.|Lines?|Theorems?|Thms?\.|Lemmas?|Lems?\.|Corollary|"
    r"Corollaries|Cor\.|Propositions?|Props?\.|Definitions?|Defs?\.|Remarks?|Examples?|Assumptions?|"
    r"Steps?|Parts?|Items?|Listings?|Cases?|Stages?|Phases?|Footnotes?|Claims?|Conjectures?|Hypothes[ie]s|"
    r"Rows?|Columns?|Pages?|pp?\.|"
    r"section|sections|figure|figures|table|tables|equation|equations|chapter|appendix|algorithm|line|lines|"
    r"theorem|lemma|step|steps|part|case|stage|phase|row|column|page|pages"
)
_REF_CJK = r"公式|定理|引理|推论|命题|定义|算法|附录|步骤|图|表|式|章|节|第"
#: A cross-reference word right before the number. English words must start a word ("baseline 72.4"
#: is not "line 72.4"); single CJK characters must not end a compound (代表 "represent", 方式 "way").
_REF_BEFORE = re.compile(
    rf"(?:(?<![A-Za-z])(?P<en>{_REF_EN})|(?P<sec>\\S|§+)|(?P<cjk>{_REF_CJK}))"
    r"(?:[\s~]|\\,|\\ |\\nobreakspace\{\})*[(（]?[\s~]*$"
)
#: Characters that may stand right before a one-character CJK reference word (如图 3, 见表 2, 附表 1).
_CJK_POINTERS = frozenset("如见由从在于和与及或、参据按依照至附子即详另同各该此其对比自")
_CJK_SINGLE = frozenset("图表式章节")
_REF_JOIN = re.compile(
    r"^(?:[\s~]|\\,)*(?:,|and|or|&|--|–|-|to|、|，|和|与|及|至|或)(?:[\s~]|\\,)*[(（]?[\s~]*$"
)
#: What may follow a number joined to a singular reference by a comma for it to still be part of the
#: list ("Figure 3, 4 and 5" but not "In Figure 3, 72 percent of the runs").
_LIST_CONTINUES = re.compile(
    r"^(?:[\s~]|\\,)*(?:,|，|、|;|；|:|：|\.(?!\d)|。|\)|）|]|and\b|or\b|&|--|–|to\b|和|与|及|至|或|所示|中|$)"
)
_DIMEN_RE = re.compile(
    r"\s*=?\s*[-+]?\s*(?:\d+(?:\.\d*)?|\.\d+)\s*(?:true\s*)?(?:pt|em|ex|cm|mm|in|bp|sp|pc|dd|cc|mu|px)"
    r"(?:\s+(?:plus|minus)\s*[-+]?\s*(?:\d+(?:\.\d*)?|\.\d+)\s*(?:fil+|pt|em|ex|cm|mm|in|bp|sp|pc|dd|cc|mu))*"
)
_COUNT_RE = re.compile(r"\s*=?\s*-?\s*\d+")
_PENALTIES = frozenset(
    "penalty tolerance pretolerance hyphenpenalty exhyphenpenalty clubpenalty widowpenalty looseness "
    "interlinepenalty brokenpenalty linepenalty adjdemerits doublehyphendemerits finalhyphendemerits "
    "binoppenalty relpenalty predisplaypenalty postdisplaypenalty displaywidowpenalty uchyph "
    "lefthyphenmin righthyphenmin".split()
)
#: Command → argument spec of arguments that are never scanned: ``m`` mandatory ``{}``, ``o``
#: optional ``[]``, ``O`` any number of optional ``[]``, ``p`` optional ``()``.
_SKIP: dict[str, str] = {
    "ov": "m", "ovn": "m", "orangeraw": "m", "orangedisclosure": "",
    "label": "m", "ref": "m", "eqref": "m", "pageref": "m", "autoref": "m", "nameref": "m", "cref": "m",
    "Cref": "m", "cpageref": "m", "Cpageref": "m", "vref": "m", "Vref": "m", "vpageref": "m",
    "labelcref": "m", "labelcpageref": "m", "crefrange": "mm", "hyperref": "o",
    "hypertarget": "m", "hyperlink": "m",
    "cite": "oom", "citep": "oom", "citet": "oom", "parencite": "oom", "textcite": "oom", "autocite": "oom",
    "footcite": "oom", "citeauthor": "oom", "citeyear": "oom", "nocite": "m",
    "includegraphics": "om", "input": "m", "include": "m", "todo": "om",
    "hspace": "m", "vspace": "m", "addvspace": "m", "setlength": "mm", "addtolength": "mm",
    "setcounter": "m", "addtocounter": "m", "stepcounter": "m", "refstepcounter": "m",
    "resizebox": "mm", "scalebox": "m", "rotatebox": "om", "raisebox": "m", "rule": "omm",
    "makebox": "oo", "framebox": "oo", "parbox": "Om", "multicolumn": "mm", "multirow": "mom",
    "cmidrule": "opm", "cline": "m", "addlinespace": "o", "toprule": "o", "midrule": "o",
    "bottomrule": "o", "specialrule": "mmm", "linespread": "m", "fontsize": "mm",
    "color": "om", "textcolor": "om", "colorbox": "om", "fcolorbox": "omm", "definecolor": "mmm",
    "numberwithin": "mm", "enlargethispage": "m", "linebreak": "o", "nolinebreak": "o",
    "pagebreak": "o", "nopagebreak": "o",
    # the name and the argument count; a default value of an optional argument is printed: scanned
    "newcommand": "mo", "renewcommand": "mo", "providecommand": "mo", "DeclareRobustCommand": "mo",
    "newenvironment": "mo", "renewenvironment": "mo",
}  # fmt: skip
#: Commands whose (first) argument is a URL: not scanned when it looks like one, else printed text.
_URL_ARG = frozenset({"url", "nolinkurl", "path", "href"})
_URL_LIKE = re.compile(r"^\s*(?:[A-Za-z][A-Za-z0-9+.-]*:|www\.|#)")
#: Commands followed by a TeX dimension (``\kern2pt``, ``\parindent=0pt``), which is not scanned.
_DIMEN_CMDS = frozenset(
    "kern mkern hskip vskip mskip moveleft moveright raise lower parindent parskip baselineskip lineskip "
    "abovedisplayskip belowdisplayskip tabcolsep arraycolsep columnsep fboxsep fboxrule arrayrulewidth "
    "extrarowheight textfloatsep floatsep intextsep abovecaptionskip belowcaptionskip leftmargin itemsep "
    "topsep parsep labelsep labelwidth emergencystretch hfuzz vfuzz doublerulesep aboverulesep "
    "belowrulesep heavyrulewidth lightrulewidth cmidrulewidth".split()
)
_TEXT_ARG = frozenset(
    "text textrm textit textbf textsf texttt textup textsl textsc textnormal mbox hbox intertext "
    "shortintertext emph".split()
)
_SCRIPT_ARG = frozenset({"textsuperscript", "textsubscript"})
_MATH_ARG = frozenset({"ensuremath"})
_MATH_ENVS = frozenset(
    "equation equation* align align* gather gather* multline multline* flalign flalign* alignat alignat* "
    "eqnarray eqnarray* math displaymath dmath dmath* subequations".split()
) - {"subequations"}
_VERBATIM_ENVS = frozenset({"verbatim", "verbatim*", "Verbatim", "lstlisting", "minted"})
_IGNORED_ENVS = frozenset({"comment"})
_ENV_SKIP: dict[str, str] = {
    "tabular": "om", "tabular*": "mom", "tabularx": "mom", "tabulary": "mom", "array": "om",
    "longtable": "om", "figure": "o", "figure*": "o", "table": "o", "table*": "o", "minipage": "Om",
    "subfigure": "Om", "subtable": "Om", "wrapfigure": "omom", "itemize": "o", "enumerate": "o",
    "description": "o", "multicols": "m", "alignat": "m", "alignat*": "m", "spacing": "m",
}  # fmt: skip

#: Commands and primitives that compute numbers or print them from TeX state (registers, counters,
#: expressions, character codes, ``\jobname`` …). A number they print never appears as digits in the
#: source, so lint-numbers cannot see it: model-written text may not use them at all
#: (``drafting.check_section``, group ``unsafe``), nor any ``\the<counter>`` (``\thepage``,
#: ``\thefootnote``): counters advance as a side effect of allowed commands — ``\footnotemark``,
#: ``\item``, equations, captions —, also invisibly (``\phantom{\footnotemark}``), so a counter can be
#: made to hold any number without ``\setcounter``.
NUMBER_COMMANDS: frozenset[str] = frozenset(
    {
        # TeX primitives that print or compute numbers
        "the", "number", "romannumeral", "numexpr", "dimexpr", "glueexpr", "muexpr", "showthe",
        "count", "dimen", "skip", "muskip", "toks", "advance", "multiply", "divide", "newcount",
        "newdimen", "newskip", "newmuskip", "newtoks", "newlength", "fontdimen", "fontname", "jobname",
        "inputlineno", "uniformdeviate", "normaldeviate", "randomseed",
        # character codes: \char57 and \symbol{`\9} print digits
        "char", "symbol", "mathchar", "Umathchar", "Umathcharnum", "delimiter", "Udelimiter", "radical",
        "Uradical", "mathaccent", "Umathaccent", "accent", "glyph", "ding",
        # LaTeX expressions and counters
        "inteval", "fpeval", "dimeval", "skipeval", "newcounter", "setcounter", "addtocounter",
        "stepcounter", "refstepcounter", "value", "arabic", "roman", "Roman", "alph", "Alph", "fnsymbol",
        "numberwithin", "counterwithin", "counterwithout", "intcalcEval", "bigintcalcEval",
    }
)  # fmt: skip
#: Prefixes of packages' calculators (``\pgfmathparse``, ``\xinteval``, ``\FPeval``): refused too.
NUMBER_COMMAND_PREFIXES: tuple[str, ...] = ("pgfmath", "xint", "FP")
#: Commands that print a number Orange or the author vouches for (a ledger value, a hand-asserted
#: number, a cross-reference).
_PRINTED = frozenset(
    {
        "ov",
        "ovn",
        "orangeraw",
        "ref",
        "eqref",
        "pageref",
        "autoref",
        "cref",
        "Cref",
        "vref",
        "Vref",
        "vpageref",
        "labelcref",
        "labelcpageref",
        "cpageref",
        "Cpageref",
    }
)
#: Font and style switches and other wrappers that print their argument and nothing else between two
#: digits (``$9\mathrm{5}$``, ``\ensuremath{9}\ensuremath{5}``, ``9\textsuperscript{5}``, ``9\bar{5}``):
#: glue, and a group after them is their argument (strict mode).
_FONT_GLUE = frozenset(
    "mathrm mathbf mathit mathsf mathtt mathnormal mathbb mathcal mathfrak mathscr mathds boldsymbol bm "
    "textrm textbf textit textsf texttt textup textnormal textsl textsc textmd emph mbox hbox text rm bf it "
    "sf tt sc sl md up displaystyle textstyle scriptstyle scriptscriptstyle mathord mathop mathbin mathrel "
    "mathopen mathclose mathpunct mathinner ensuremath operatorname textsuperscript textsubscript smash "
    "fbox boxed underline overline hat bar tilde vec dot ddot check breve acute grave widehat widetilde "
    "overbrace underbrace rmfamily sffamily ttfamily bfseries mdseries itshape upshape slshape scshape "
    "normalfont boldmath unboldmath tiny scriptsize footnotesize small normalsize large Large LARGE huge "
    "Huge".split()
)
#: Commands that print nothing between two digits (strict mode: glue, ``\relax95.\relax3`` prints
#: "95.3"): no-ops, grouping, breaks that need not happen, invisible struts, spacing that may be
#: zero, paragraph-shape switches.
_SILENT = frozenset(
    "relax null empty protect leavevmode unskip ignorespaces nobreak allowbreak break noindent indent strut "
    "mathstrut begingroup endgroup bgroup egroup nonumber notag xspace selectfont limits nolimits "
    "displaylimits centering raggedright raggedleft space hfil hfill hss hfilneg thinspace negthinspace "
    "medspace negmedspace thickspace negthickspace smallskip medskip bigskip nobreakdash".split()
)
#: Commands with arguments that print nothing (or only their last argument, which is then glue as
#: well): name → argument spec as in :data:`_SKIP` (strict mode).
_SILENT_ARGS: dict[str, str] = {
    "label": "m", "index": "m", "glossary": "m", "hspace": "m", "vspace": "m", "addvspace": "m",
    "phantom": "m", "hphantom": "m", "vphantom": "m", "color": "om", "textcolor": "om", "colorbox": "om",
    "fcolorbox": "omm", "linebreak": "o", "nolinebreak": "o", "pagebreak": "o", "nopagebreak": "o",
    "enlargethispage": "m", "setlength": "mm", "addtolength": "mm", "fontsize": "mm", "linespread": "m",
    "hyperlink": "m", "hypertarget": "m", "href": "om", "raisebox": "moo", "makebox": "oo",
    "framebox": "oo", "parbox": "Om", "resizebox": "mm", "scalebox": "m", "rotatebox": "om",
    "marginpar": "om", "llap": "", "rlap": "", "clap": "", "mathllap": "", "mathrlap": "", "mathclap": "",
}  # fmt: skip
#: Commands that print a visible mark that is neither a digit nor a decimal sign (operators,
#: relations, letters, delimiters, spaces, structure): an exempt number next to one is not glued to
#: anything (strict mode). Any other command next to an exempt number counts as hiding something.
_SEPARATORS = frozenset(
    """
    quad qquad enspace enskip ldots dots cdots vdots ddots textellipsis dotsc dotsb dotsm dotsi dotso
    times cdot pm mp div ast star circ bullet diamond oplus ominus otimes oslash odot cup cap sqcup sqcap
    vee wedge setminus wr uplus amalg dagger ddagger bigcirc triangleleft triangleright intercal
    leq le geq ge neq ne equiv approx sim simeq cong propto ll gg prec succ preceq succeq subset supset
    subseteq supseteq subsetneq supsetneq in ni notin mid nmid parallel perp models vdash dashv leqslant
    geqslant lesssim gtrsim doteq asymp coloneqq eqqcolon triangleq approxeq colon
    to gets mapsto rightarrow leftarrow leftrightarrow Rightarrow Leftarrow Leftrightarrow iff implies
    impliedby longrightarrow longleftarrow longmapsto Longrightarrow Longleftarrow Longleftrightarrow
    uparrow downarrow Uparrow Downarrow updownarrow nearrow searrow swarrow nwarrow hookrightarrow
    hookleftarrow rightharpoonup leftharpoonup
    sum prod coprod int iint iiint oint bigcup bigcap bigoplus bigotimes bigodot bigvee bigwedge bigsqcup
    biguplus log ln lg exp sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh coth max min sup
    inf lim liminf limsup arg det dim ker deg gcd hom Pr mod bmod pmod
    frac dfrac tfrac cfrac binom dbinom tbinom sqrt over choose atop
    alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi pi varpi
    rho varrho sigma varsigma tau upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma
    Upsilon Phi Psi Omega
    infty partial nabla ell hbar imath jmath emptyset varnothing forall exists nexists neg lnot top bot
    prime angle triangle square Box checkmark aleph Re Im wp
    langle rangle lvert rvert lVert rVert vert Vert lfloor rfloor lceil rceil lbrace rbrace lbrack rbrack
    backslash left right big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr Biggl Biggr bigm Bigm biggm
    item par newline newpage clearpage section subsection subsubsection paragraph subparagraph caption
    footnote footnotemark footnotetext todo hline toprule midrule bottomrule cmidrule cline addlinespace
    multicolumn multirow includegraphics
    S P dag ddag textbullet textendash textemdash textasciitilde textbar textbackslash textless textgreater
    textdegree textpm texttimes textdiv copyright textregistered texttrademark pounds euro textquoteleft
    textquoteright textquotedblleft textquotedblright LaTeX TeX LaTeXe LuaTeX LuaLaTeX XeTeX XeLaTeX
    """.split()
)
#: Delimiter commands followed by ``.`` print the null delimiter (nothing): glue then.
_DELIMITER_CMDS = frozenset(
    "left right big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr Biggl Biggr bigm Bigm biggm".split()
)
#: Control symbols: thin spaces (glue), ``\/`` ``\-`` ``\*`` (print nothing unless a line breaks
#: there) and the ones that print a visible character; any other one (accents ``\'``, ``\.`` …) hides
#: what it applies to.
_GLUE_SYMBOLS = frozenset("!,:;>")
_SILENT_SYMBOLS = frozenset("/-*")
_SEPARATOR_SYMBOLS = frozenset(" \\%&#$_{}|[]\t\n")
#: Environments that start or end a display or a paragraph: nothing is glued across them. Any other
#: environment (``tabular``, ``minipage``, ``math`` …) is an inline box: an exempt number next to it
#: is reported (strict mode).
_DISPLAY_ENVS = frozenset(
    "equation equation* align align* gather gather* multline multline* flalign flalign* alignat alignat* "
    "eqnarray eqnarray* displaymath center flushleft flushright figure figure* table table* itemize "
    "enumerate description quote quotation verse abstract proof theorem lemma corollary proposition "
    "definition remark example assumption conjecture claim observation fact hypothesis problem notation "
    "algorithm algorithmic subequations list trivlist verbatim verbatim* lstlisting threeparttable "
    "tablenotes wrapfigure subfigure subtable longtable".split()
)
#: References that print a bare counter value ("87"): in strict mode only after a reference word
#: (``Table~\ref{…}``, ``page~\pageref{…}``, ``图~\ref{…}``), like a typed integer. ``\eqref`` prints
#: its number in parentheses and ``\autoref`` / ``\cref`` print the name of what they refer to.
_BARE_REFS = frozenset({"ref", "pageref", "vref", "Vref", "vpageref", "labelcref", "labelcpageref"})
_LIST_ENVS = frozenset({"itemize", "enumerate", "description"})
_CONTROL_WORD = re.compile(r"\\([A-Za-z]+)")
_TABULAR_ENVS = frozenset({"tabular", "tabular*", "tabularx", "tabulary", "array", "longtable"})
#: Characters that print nothing (format characters, combining marks: ``9\u200b5``).
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Mn", "Me"})

Context = Literal["text", "math", "listing"]


class LintFinding(BaseModel):
    file: str
    line: int
    column: int
    code: Literal["unsourced_number", "unknown_value_key", "invalid_value_key"]
    number: str | None = None
    key: str | None = None
    context: Context = "text"
    suggestion: str | None = None
    """A value key that prints as this number, when there is one (``\\ov{<suggestion>}``)."""


class RawNumber(BaseModel):
    """A number inside ``\\orangeraw{}``: asserted by the author, not from the ledger."""

    file: str
    line: int
    column: int
    text: str


class LintReport(BaseModel):
    files: list[str] = Field(default_factory=list)
    findings: list[LintFinding] = Field(default_factory=list)
    raw: list[RawNumber] = Field(default_factory=list)
    keys_used: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.findings

    def as_json(self) -> dict[str, object]:
        data = self.model_dump(mode="json")
        data["ok"] = self.ok
        return data


@dataclass
class _Frame:
    kind: str  # root | group | math | env
    mode: str  # text | math
    exempt: bool = False
    script: bool = False
    closer: str | None = None  # for math frames: $, $$, \), \]
    env: str | None = None
    tag: bool = False  # inside \tag{…}: integers are equation numbers, other numbers are reported
    owner: str | None = None  # the command whose argument this group is (\frac, \mathrm …)
    owner_start: int | None = None  # where that command starts


_Owner = tuple[str | None, int | None]  # (command name, offset of its backslash)


@dataclass
class _Scan:
    text: str
    file: str
    values: Mapping[str, PaperValue]
    index: LineIndex
    findings: list[LintFinding] = field(default_factory=list)
    raw: list[RawNumber] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    stack: list[_Frame] = field(default_factory=lambda: [_Frame("root", "text")])
    pending: str | None = None  # text | math | script | tag: mode of the next group
    last_ref_end: int = -1
    last_ref_plural: bool = False
    strict: bool = False  # model output (see the module docstring)
    printed_ends: set[int] = field(default_factory=set)  # ends of \ov / \ref … (strict mode)
    closed_owner: dict[int, _Owner] = field(default_factory=dict)  # end of a scanned group → its owner
    open_owner: dict[int, _Owner] = field(default_factory=dict)  # offset of a group's "{" → its owner
    spans: dict[int, tuple[int, str]] = field(default_factory=dict)
    """End of every command the scan consumed (with its skipped arguments) → ``(start, name)``;
    ``name`` is ``begin:<env>`` / ``end:<env>`` for environments, the character for control symbols."""

    @property
    def top(self) -> _Frame:
        return self.stack[-1]

    # --- reporting ----------------------------------------------------------------------------
    def report(self, start: int, number: str, context: Context) -> None:
        line, col = self.index.position(start)
        if any(
            f.code == "unsourced_number" and (f.line, f.column) == (line, col) for f in self.findings[-3:]
        ):
            return  # the same place, reported once
        self.findings.append(
            LintFinding(
                file=self.file,
                line=line,
                column=col,
                code="unsourced_number",
                number=number,
                context=context,
                suggestion=_suggest(number, self.values),
            )
        )

    def key_used(self, start: int, key: str) -> None:
        line, col = self.index.position(start)
        key = key.strip()
        if not VALUE_KEY_RE.match(key):
            self.findings.append(
                LintFinding(file=self.file, line=line, column=col, code="invalid_value_key", key=key[:120])
            )
            return
        if key not in self.values:
            self.findings.append(
                LintFinding(
                    file=self.file, line=line, column=col, code="unknown_value_key", key=key, suggestion=None
                )
            )
        if key not in self.keys:
            self.keys.append(key)

    def raw_numbers(self, start: int, content: str) -> None:
        for m in _NUM_RE.finditer(content):
            line, col = self.index.position(start + m.start())
            self.raw.append(RawNumber(file=self.file, line=line, column=col, text=m.group(0)))

    def listing(self, start: int, content: str) -> None:
        for m in _NUM_RE.finditer(content):
            self.report(start + m.start(), m.group(0), "listing")

    # --- argument skipping --------------------------------------------------------------------
    def skip_args(self, i: int, spec: str, name: str | None = None) -> int:
        s = self.text
        for kind in spec:
            j = skip_space(s, i)
            if kind in "oO":
                while j < len(s) and s[j] == "[":
                    group = read_group(s, j, "[")
                    if group is None:
                        return j
                    i = group[1]
                    j = skip_space(s, i)
                    if kind == "o":
                        break
                continue
            if kind == "p":
                if j < len(s) and s[j] == "(":
                    group = read_group(s, j, "(")
                    if group is not None:
                        i = group[1]
                continue
            # mandatory: a braced group, or a single token
            if j < len(s) and s[j] == "{":
                group = read_group(s, j)
                if group is None:
                    return j
                content = group[0]
                if name in ("ov", "ovn"):
                    self.key_used(j + 1, content)
                elif name == "orangeraw":
                    self.raw_numbers(j + 1, content)
                i = group[1]
            elif j < len(s) and s[j] == "\\":
                m = re.compile(r"\\(?:[A-Za-z@]+|.)").match(s, j)
                i = m.end() if m else j + 1
            else:
                return i
        return i

    # --- numbers --------------------------------------------------------------------------------
    def number(self, start: int, end: int, tok: str) -> None:
        if self.top.exempt:
            return
        context = self._judge(start, end, tok)
        if context is None and self.strict and self._glued(start, end):
            context = "math" if self.top.mode == "math" else "text"
        if context is not None:
            self.report(start, tok, context)

    def _judge(self, start: int, end: int, tok: str) -> Context | None:
        """``None`` when the number is exempt, else the context it is reported in."""
        frame = self.top
        integer = tok.isdigit()
        # names and cross-references: integers only in strict mode (a decimal there hides a result)
        loose = integer or not self.strict
        if self._in_tag():
            return None if integer else "text"  # an equation number
        if frame.mode == "math":
            if not integer:
                return "math"
            if frame.script or self._in_script() or int(tok) <= 10:
                return None
            return "math"
        s = self.text
        prev = s[start - 1] if start > 0 else ""
        nxt = s[end] if end < len(s) else ""
        # a name is glued to a letter TeX prints: in model text not to the end of a control word
        # (``\relax95`` prints "95")
        letter = _printed_letter if self.strict else _latin_letter_at
        if loose and (letter(s, start - 1) or (prev == "_" and (not self.strict or letter(s, start - 2)))):
            return None
        if loose and prev in "-‐" and start > 1 and letter(s, start - 2):
            return None
        suffix = re.match(r"[A-Za-z]+", s[end : end + 8])
        if suffix:
            word = suffix.group(0)
            if loose and word.lower() in ("st", "nd", "rd", "th", "d"):
                return None
            if word == "s" and _YEAR_RE.fullmatch(tok):
                return None
            return "text"
        if _YEAR_RE.fullmatch(tok) and nxt not in ("%", "×") and not s[end : end + 2].startswith("\\%"):
            return None
        if loose and "," not in tok and self._after_reference_word(start, end):
            return None
        if integer and self._continues_reference_list(start, end):
            return None
        if prev == "(" and nxt == ")" and integer and 1 <= int(tok) <= 20:
            return None
        return "text"

    def _after_reference_word(self, start: int, end: int) -> bool:
        """A reference word (Section, Table, 图 …) stands right before ``start``; remembers the list."""
        s = self.text
        ref = _REF_BEFORE.search(s, max(0, start - 48), start)
        if ref is None or not _ref_word_ok(s, ref):
            return False
        self.last_ref_end = end
        word = ref.group("en") or ref.group("sec") or ""
        self.last_ref_plural = word.rstrip(".").endswith("s") or word.startswith("§§")
        return True

    def _continues_reference_list(self, start: int, end: int) -> bool:
        """``[start, end)`` is a further item of the reference list before it ("Sections 3 and 4")."""
        s = self.text
        if not 0 <= self.last_ref_end < start:
            return False
        join = s[self.last_ref_end : start]
        if _REF_JOIN.match(join) and (
            not ("," in join or "，" in join) or self.last_ref_plural or _LIST_CONTINUES.match(s[end : end + 12])
        ):
            self.last_ref_end = end
            return True
        return False

    # --- strict mode: numbers glued together ----------------------------------------------------
    def _owner_at(self, i: int) -> _Owner:
        """The command whose argument the group opened at ``i`` is (with the offset of its backslash):
        the control word right before it (also after its skipped arguments: ``\\textcolor{red}{5}``),
        before an optional argument the scan read (``\\sqrt[3]{x}``), or the owner of the argument
        that closes right before it (``\\frac{1}{2}``)."""
        s = self.text
        j = i - 1
        while j >= 0 and s[j] in " \t\n":
            j -= 1
        if j < 0:
            return None, None
        span = self.spans.get(j + 1)
        if span is not None:
            start, name = span
            return (None, None) if (not name[:1].isalpha() or ":" in name) else (name, start)
        if s[j] == "}":
            return self.closed_owner.get(j + 1, (None, None))
        if s[j] == "]":
            k = s.rfind("[", 0, j)
            if k < 0 or "{" in s[k:j] or "}" in s[k:j]:
                return None, None
            return self._owner_at(k)
        return None, None

    def _glue_forward(self, k: int, math: bool) -> tuple[int, bool, bool]:
        """``(offset, math, hidden)``: the first offset at or after ``k`` that is not glue (prints
        nothing between two digits); whether it is in math (``$``, ``\\(``, ``\\)`` switch; white space
        is glue in math only); and whether the scan stopped at a command that may hide what it prints
        (one that is neither glue nor a visible separator, :func:`_kind_of`)."""
        s, n = self.text, len(self.text)
        frames = [f for f in self.stack if f.kind == "group"]  # the groups the number is in
        entered: list[str | None] = []  # groups opened during the scan (their owners)
        closed: object = _NOTHING  # owner of the group that closed right before (``}{``)
        wrapper: str | None = None  # a wrapper whose argument the next "{" is
        while k < n:
            ch = s[k]
            if ch == "}":
                owner = entered.pop() if entered else (frames.pop().owner if frames else None)
                closed, wrapper, k = owner, None, k + 1
                continue
            if ch == "{":
                if closed is not _NOTHING and wrapper is None:
                    kind = _kind_of(closed) if isinstance(closed, str) else "wrapper"
                    if kind == "separator":
                        return k, math, False  # the next argument of \frac{1}{2}
                    if kind != "wrapper":
                        return k, math, True  # \textcolor{red}{9}{5}
                entered.append(wrapper)
                closed, wrapper, k = _NOTHING, None, k + 1
                continue
            if ch == "$":
                math, k = not math, k + 1
                continue
            if math and ch in " \t\n":
                k += 1
                continue
            if not ch.isascii() and unicodedata.category(ch) in _INVISIBLE_CATEGORIES:
                k += 1
                continue
            if ch != "\\" or k + 1 >= n:
                return k, math, False
            closed = _NOTHING
            c = s[k + 1]
            if not (c.isascii() and c.isalpha()):
                if c in "()":
                    math, k = c == "(", k + 2
                    continue
                if c in _GLUE_SYMBOLS or c in _SILENT_SYMBOLS:
                    k += 2
                    continue
                return k, math, c not in _SEPARATOR_SYMBOLS
            m = _CONTROL_WORD.match(s, k)
            assert m is not None
            name, j = m.group(1), m.end()
            kind = _kind_of(name)
            if kind == "printed":
                return k, math, False
            if name in ("begin", "end"):
                group = read_group(s, skip_space(s, j))
                return k, math, group is None or group[0].strip() not in _DISPLAY_ENVS
            if name in _DELIMITER_CMDS and s.startswith(".", skip_space(s, j)):
                k = skip_space(s, j) + 1  # \left. \right.: the null delimiter prints nothing
                continue
            if kind == "wrapper":
                wrapper, k = name, j
                continue
            if kind == "silent":
                if j < n and s[j] == "*":
                    j += 1
                if name in _SILENT_ARGS:
                    j = _skip_spec(s, j, _SILENT_ARGS[name])
                elif name in _DIMEN_CMDS:
                    dim = _DIMEN_RE.match(s, j)
                    j = dim.end() if dim else j
                elif name in _PENALTIES:
                    count = _COUNT_RE.match(s, j)
                    j = count.end() if count else j
                k = j
                continue
            return k, math, kind == "hidden"
        return k, math, False

    def _glue_backward(self, k: int, math: bool) -> tuple[int, bool]:
        """Smallest ``j <= k`` such that ``s[j:k]`` is glue only (it stops at the end of a printed
        value), and whether ``s[j - 1]`` is in math. Every command before ``k`` was read already
        (:attr:`spans`): glue, silent and unknown commands are skipped with their arguments (what they
        print themselves is checked from the number before them), separators stop."""
        s = self.text
        while k > 0:
            if k in self.printed_ends:
                return k, math
            span = self.spans.get(k)
            if span is not None:
                start, name = span
                if _kind_of(name) == "separator":
                    return k, math
                if name in ("(", ")"):
                    math = name == ")"
                k = start
                continue
            ch = s[k - 1]
            if ch in "{}":
                owner, start = (self.open_owner if ch == "{" else self.closed_owner).get(
                    k - 1 if ch == "{" else k, (None, None)
                )
                kind = _kind_of(owner) if owner else "wrapper"
                if kind == "separator":
                    return k, math  # \frac{1}{2}
                k = start if kind != "wrapper" and start is not None else k - 1
                continue
            if ch == "$":
                math, k = not math, k - 1
                continue
            if math and ch in " \t\n":
                k -= 1
                continue
            if ch == "." and k - 1 in self.spans and self.spans[k - 1][1] in _DELIMITER_CMDS:
                k = self.spans[k - 1][0]  # \left. \right.
                continue
            if not ch.isascii() and unicodedata.category(ch) in _INVISIBLE_CATEGORIES:
                k -= 1
                continue
            return k, math
        return k, math

    def _printed_at(self, k: int) -> bool:
        m = _CONTROL_WORD.match(self.text, k)
        return m is not None and m.group(1) in _PRINTED

    def _joiner(self, k: int, math: bool) -> bool:
        """``s[k]`` joins two digits into one printed number: ``.``; ``,`` in text (a space after it
        is not glue there), in math only as ``{,}`` (a bare comma prints a space after it)."""
        s = self.text
        if not 0 <= k < len(s):
            return False
        if s[k] == ".":
            return True
        if s[k] == ",":
            return s[k - 1 : k + 2] == "{,}" if math else True
        return False

    def _glued(self, start: int, end: int) -> bool:
        s = self.text
        here = self.top.mode == "math"
        k, math, hidden = self._glue_forward(end, here)
        if hidden:
            return True
        if k < len(s):
            if s[k].isdigit() or self._printed_at(k):
                return True
            if self._joiner(k, math):
                j, _, hidden = self._glue_forward(k + 1, math)
                if hidden or (j < len(s) and (s[j].isdigit() or self._printed_at(j))):
                    return True
        return self._glued_before(start, here)

    def _glued_before(self, start: int, here: bool) -> bool:
        s = self.text
        k, math = self._glue_backward(start, here)
        if k in self.printed_ends or (k > 0 and s[k - 1].isdigit()):
            return True
        if k > 0 and self._joiner(k - 1, math):
            j, _ = self._glue_backward(k - 1, math)
            if j in self.printed_ends or (j > 0 and s[j - 1].isdigit()):
                return True
        return False

    def printed(self, start: int, end: int, name: str) -> None:
        """A ``\\ov`` / ``\\ref`` … at ``[start, end)`` (strict mode): reported when it directly
        follows another printed value (``\\ref{a}.\\ref{b}`` prints "3.2"), and a reference that prints
        a bare counter value (:data:`_BARE_REFS`) unless a reference word stands before it ("Accuracy
        is \\ref{x} percent" prints any counter value as a result); digits glued to it are reported on
        their own."""
        here = self.top.mode == "math"
        k, math = self._glue_backward(start, here)
        glued = k in self.printed_ends
        if not glued and k > 0 and self._joiner(k - 1, math):
            glued = self._glue_backward(k - 1, math)[0] in self.printed_ends
        bare = name in _BARE_REFS and not (
            self._after_reference_word(start, end) or self._continues_reference_list(start, end)
        )
        if glued or bare:
            self.report(start, self.text[start:end], "math" if here else "text")
        self.printed_ends.add(end)

    def _in_tag(self) -> bool:
        for frame in reversed(self.stack):
            if frame.tag:
                return True
            if frame.kind in ("math", "env"):
                return False
        return False

    def _in_script(self) -> bool:
        for frame in reversed(self.stack):
            if frame.script:
                return True
            if frame.kind in ("math", "env"):
                return False
        return False

    # --- main loop ------------------------------------------------------------------------------
    def run(self, start: int = 0, stop: int | None = None) -> None:
        s = self.text
        n = len(s) if stop is None else stop
        i = start
        while i < n:
            ch = s[i]
            if self.pending and ch not in " \t\r\n{":
                self.pending = None
            if ch == "\\":
                i = self.command(i)
                continue
            if ch == "{":
                top = self.top
                mode = top.mode
                script = False
                tag = False
                if self.pending == "text":
                    mode = "text"
                elif self.pending == "math":
                    mode = "math"
                elif self.pending == "script":
                    script = True
                elif self.pending == "tag":
                    mode, tag = "text", True
                self.pending = None
                owner, owner_start = self._owner_at(i)
                self.open_owner[i] = (owner, owner_start)
                self.stack.append(
                    _Frame(
                        "group", mode, exempt=top.exempt, script=script, tag=tag, owner=owner,
                        owner_start=owner_start,
                    )
                )  # fmt: skip
                i += 1
                continue
            if ch == "#":  # a macro parameter (#1, ##1) is not a number
                j = i
                while j < n and s[j] == "#":
                    j += 1
                i = j + 1 if j < n and s[j].isdigit() else j
                continue
            if ch == "}":
                if len(self.stack) > 1 and self.top.kind == "group":
                    frame = self.stack.pop()
                    self.closed_owner[i + 1] = (frame.owner, frame.owner_start)
                i += 1
                continue
            if ch == "$":
                if s.startswith("$$", i):
                    self.math_toggle("$$")
                    i += 2
                else:
                    self.math_toggle("$")
                    i += 1
                continue
            if ch in "_^" and self.top.mode == "math":
                j = skip_space(s, i + 1)
                if j < n and s[j] == "{":
                    self.pending = "script"
                    i = j
                    continue
                if j < n and s[j].isdigit():
                    i = j + 1  # a single-digit script
                    continue
                i += 1
                continue
            if ch == "[" and s.startswith("[@", i) and self.top.mode == "text":
                close = s.find("]", i)
                newline = s.find("\n", i)
                if close < 0 or (0 <= newline < close):
                    close = newline if newline >= 0 else n - 1
                i = close + 1
                continue
            if ch.isdigit():
                m = _NUM_RE.match(s, i)
                if m is None:  # a Unicode digit the pattern does not cover (superscript ⁹ …)
                    if self.strict and not self.top.exempt:
                        self.report(i, ch, "math" if self.top.mode == "math" else "text")
                    i += 1
                    continue
                self.number(i, m.end(), m.group(0))
                i = m.end()
                continue
            if self.strict and not ch.isascii() and unicodedata.category(ch) in ("No", "Nl"):
                if not self.top.exempt:  # ½, Ⅸ, ① …
                    self.report(i, ch, "math" if self.top.mode == "math" else "text")
            i += 1

    def subscan(self, start: int, stop: int) -> None:
        """Scan ``[start, stop)`` as text on its own (a column specification part, strict mode)."""
        sub = _Scan(text=self.text, file=self.file, values=self.values, index=self.index, strict=self.strict)
        sub.run(start, stop)
        self.findings.extend(sub.findings)
        self.raw.extend(sub.raw)
        self.keys.extend(k for k in sub.keys if k not in self.keys)
        self.printed_ends |= sub.printed_ends

    def colspec(self, start: int, stop: int) -> None:
        """The printed parts of a column specification in ``[start, stop)``: ``@{…}``, ``!{…}``,
        ``>{…}``, ``<{…}`` (strict mode)."""
        s = self.text
        k = start
        while k < stop:
            if s[k] in "@!<>":
                j = skip_space(s, k + 1)
                if j < stop and s[j] == "{":
                    group = read_group(s, j)
                    if group is not None and group[1] <= stop:
                        self.subscan(j + 1, group[1] - 1)
                        k = group[1]
                        continue
            k += 1

    def math_toggle(self, closer: str) -> None:
        if self.top.kind == "math" and self.top.closer == closer:
            self.stack.pop()
        elif self.top.mode == "text":
            self.stack.append(_Frame("math", "math", exempt=self.top.exempt, closer=closer))

    def command(self, i: int) -> int:
        """Read the command at ``i`` (with the arguments that are not scanned); records its span."""
        end = self._command(i)
        s = self.text
        if end > i + 1:
            m = _CONTROL_WORD.match(s, i)
            if m is None:
                name = s[i + 1]
            elif m.group(1) in ("begin", "end"):
                group = read_group(s, skip_space(s, m.end()))
                name = f"{m.group(1)}:{group[0].strip() if group else ''}"
            else:
                name = m.group(1)
            self.spans[end] = (i, name)
        return end

    def _command(self, i: int) -> int:
        s = self.text
        n = len(s)
        if i + 1 >= n:
            return n
        nxt = s[i + 1]
        if not (nxt.isascii() and (nxt.isalpha() or nxt == "@")):
            if nxt in "([":
                self.stack.append(
                    _Frame("math", "math", exempt=self.top.exempt, closer="\\" + {"(": ")", "[": "]"}[nxt])
                )
                return i + 2
            if nxt in ")]":
                if self.top.kind == "math" and self.top.closer == "\\" + nxt:
                    self.stack.pop()
                return i + 2
            if nxt == "\\":
                j = i + 2
                if j < n and s[j] == "*":
                    j += 1
                return self.skip_args(j, "o")
            return i + 2
        m = re.compile(r"[A-Za-z]+").match(s, i + 1)
        if m is None:  # \@ and other control symbols
            return i + 2
        name = m.group(0)
        j = m.end()
        if j < n and s[j] == "*" and name not in ("begin", "end"):
            j += 1
        if name == "begin":
            return self.begin(j)
        if name == "end":
            return self.end(j)
        if name == "verb":
            if j < n and s[j] == "*":
                j += 1
            if j < n:
                delim = s[j]
                close = s.find(delim, j + 1)
                if close < 0:
                    return n
                self.listing(j + 1, s[j + 1 : close])
                return close + 1
            return j
        if name == "renewcommand":
            k = skip_space(s, j)
            if s.startswith("{\\arraystretch}", k) or s.startswith("\\arraystretch", k):
                return self.skip_args(j, "mm")
        if name in _URL_ARG:
            k = skip_space(s, j)
            if name == "href" and k < n and s[k] == "[":
                opt = read_group(s, k, "[")
                k = skip_space(s, opt[1]) if opt else k
            group = read_group(s, k)
            if group is not None and _URL_LIKE.match(group[0]):
                if self.strict and name != "href" and any(c.isdigit() for c in group[0]):
                    self.report(i, s[i : group[1]], "text")  # a printed URL: no digits in model text
                return group[1]  # a link target: not printed as a number
            return k  # not a URL: printed, scanned as text
        if name == "tag":
            self.pending = "tag"
            return j
        if self.strict and name == "todo":
            return self.skip_args(j, "o")  # the note is printed: scanned
        if self.strict and name == "multicolumn":
            end = self.skip_args(j, "mm")
            self.colspec(j, end)
            return end
        if name in _SKIP:
            end = self.skip_args(j, _SKIP[name], name)
            if self.strict and name in _PRINTED:
                self.printed(i, end, name)
            return end
        if name in _PENALTIES:
            mm = _COUNT_RE.match(s, j)
            return mm.end() if mm else j
        if name in _TEXT_ARG:
            self.pending = "text"
            return j
        if name in _SCRIPT_ARG:
            self.pending = "script"
            return j
        if name in _MATH_ARG:
            self.pending = "math"
            return j
        if name in _DIMEN_CMDS:
            dim = _DIMEN_RE.match(s, j)
            if dim:
                return dim.end()
        return j

    def begin(self, j: int) -> int:
        s = self.text
        k = skip_space(s, j)
        group = read_group(s, k)
        if group is None:
            return j
        env = group[0].strip()
        i = group[1]
        if env in _VERBATIM_ENVS or env in _IGNORED_ENVS:
            end_marker = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}")
            m = end_marker.search(s, i)
            stop = m.start() if m else len(s)
            if env in _VERBATIM_ENVS:
                body_start = i
                if env == "lstlisting" and s.startswith("[", skip_space(s, i, newlines=False)):
                    opt = read_group(s, skip_space(s, i, newlines=False), "[")
                    body_start = opt[1] if opt else i
                elif env == "minted":
                    body_start = self.skip_args(i, "om")
                self.listing(body_start, s[body_start:stop])
            return m.end() if m else len(s)
        mode = "math" if env in _MATH_ENVS else self.top.mode
        self.stack.append(_Frame("env", mode, exempt=self.top.exempt, env=env))
        spec = _ENV_SKIP.get(env)
        if self.strict and env in _LIST_ENVS:
            return i  # list labels are printed: scanned
        end = self.skip_args(i, spec) if spec else i
        if self.strict and env in _TABULAR_ENVS:
            self.colspec(i, end)
        return end

    def end(self, j: int) -> int:
        s = self.text
        k = skip_space(s, j)
        group = read_group(s, k)
        if group is None:
            return j
        env = group[0].strip()
        for depth in range(len(self.stack) - 1, 0, -1):
            if self.stack[depth].kind == "env" and self.stack[depth].env == env:
                del self.stack[depth:]
                break
        return group[1]


def _ref_word_ok(s: str, ref: re.Match[str]) -> bool:
    """The reference word starts a word: no Latin letter before an English one (the search window
    may start inside a word), and a one-character CJK word does not end a compound (代表 2, 方式 3)."""
    if ref.group("en"):
        k = ref.start("en")
        return k == 0 or not _latin_letter(s[k - 1])
    cjk = ref.group("cjk")
    if not cjk or cjk not in _CJK_SINGLE:
        return True
    k = ref.start("cjk")
    prev = s[k - 1] if k > 0 else ""
    return not prev or not _cjk(prev) or prev in _CJK_POINTERS


def _cjk(ch: str) -> bool:
    return "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"


def _latin_letter(ch: str) -> bool:
    return bool(ch) and ch.isalpha() and ord(ch) < 0x2E80


def _latin_letter_at(s: str, k: int) -> bool:
    return k >= 0 and _latin_letter(s[k])


def _active_backslash(s: str, k: int) -> bool:
    """``s[k]`` is a backslash that starts a control sequence (not the second half of ``\\\\``)."""
    n = 0
    while k - n >= 0 and s[k - n] == "\\":
        n += 1
    return n % 2 == 1


def _printed_letter(s: str, k: int) -> bool:
    """``s[k]`` is a Latin letter that TeX prints: not part of the name of a control word (the ``x``
    of ``\\relax95``, which prints "95")."""
    if not _latin_letter_at(s, k):
        return False
    if not s[k].isascii():
        return True  # control words are made of ASCII letters
    j = k
    while j >= 0 and s[j].isascii() and s[j].isalpha():
        j -= 1
    return not (j >= 0 and _active_backslash(s, j))


#: No group closed right before (:meth:`_Scan._glue_forward`).
_NOTHING = object()


def _kind_of(name: str) -> str:
    """What a command (or a control symbol, ``begin:<env>`` / ``end:<env>``) prints between two
    digits (strict mode): ``printed`` (a value: :data:`_PRINTED`), ``wrapper`` (its argument:
    :data:`_FONT_GLUE`), ``silent`` (nothing: :data:`_SILENT`, :data:`_SILENT_ARGS`, spacing that may be
    zero, thin spaces), ``separator`` (a visible mark that is no digit: :data:`_SEPARATORS`, display
    environments) or ``hidden`` — anything else, which may print nothing as well as digits from
    elsewhere, so an exempt number next to it is reported."""
    if name in _PRINTED:
        return "printed"
    if name.startswith(("begin:", "end:")):
        return "separator" if name.split(":", 1)[1] in _DISPLAY_ENVS else "hidden"
    if len(name) == 1 and not name.isalpha():
        if name in _GLUE_SYMBOLS or name in _SILENT_SYMBOLS or name in ("(", ")"):
            return "silent"
        return "separator" if name in _SEPARATOR_SYMBOLS else "hidden"
    if name in _FONT_GLUE:
        return "wrapper"
    if name in _SILENT or name in _SILENT_ARGS or name in _DIMEN_CMDS or name in _PENALTIES:
        return "silent"
    return "separator" if name in _SEPARATORS else "hidden"


def _skip_spec(s: str, i: int, spec: str) -> int:
    """End of the arguments ``spec`` (as in :data:`_SKIP`) of a command whose name ends at ``i``."""
    for kind in spec:
        j = skip_space(s, i)
        if kind in "oO":
            while j < len(s) and s[j] == "[":
                group = read_group(s, j, "[")
                if group is None:
                    return j
                i = group[1]
                j = skip_space(s, i)
                if kind == "o":
                    break
            continue
        if j < len(s) and s[j] == "{":
            group = read_group(s, j)
            if group is None:
                return j
            i = group[1]
        elif j < len(s) and s[j] == "\\":
            m = re.compile(r"\\(?:[A-Za-z]+|.)").match(s, j)
            i = m.end() if m else j + 1
        elif j < len(s) and kind == "m":
            i = j + 1  # a single character argument
    return i


def _suggest(number: str, values: Mapping[str, PaperValue]) -> str | None:
    """A key whose printed number equals ``number`` (thousands separators ignored)."""
    wanted = number.replace(",", "")
    for key in sorted(values):
        v = values[key]
        printed = v.text.split(" ", 1)[0].rstrip("%")
        if printed == wanted:
            return key
        try:
            if float(wanted) == v.value:
                return key
        except ValueError:
            continue
    return None


def lint_text(
    text: str, *, file: str, values: Mapping[str, PaperValue] | None = None, strict: bool = False
) -> LintReport:
    """Lint one source text (see the module docstring; ``strict``: text a model wrote)."""
    scan = _Scan(
        text=strip_comments(text), file=file, values=values or {}, index=LineIndex.of(text), strict=strict
    )
    scan.run()
    return LintReport(files=[file], findings=scan.findings, raw=scan.raw, keys_used=scan.keys)


def lint_files(
    sources: Iterable[tuple[str, str]], *, values: Mapping[str, PaperValue] | None = None
) -> LintReport:
    """Lint ``(file, text)`` pairs into one report."""
    report = LintReport()
    for file, text in sources:
        part = lint_text(text, file=file, values=values)
        report.files.append(file)
        report.findings.extend(part.findings)
        report.raw.extend(part.raw)
        for key in part.keys_used:
            if key not in report.keys_used:
                report.keys_used.append(key)
    return report
