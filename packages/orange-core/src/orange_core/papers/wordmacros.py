r"""The macros of a paper, expanded the way TeX does it: one pass from left to right.

No macro is left to pandoc: a macro can hide a table, a label, a condition or a formula that the passes have
to see, and which one does cannot be told from its body alone. The pass reads the text like TeX: the
replacement of a macro is put in front of the rest and read again, definitions hold until their group
ends, a condition that is known drops the branch not taken. Scopes, definitions inside arguments and
bodies, and macros that open or close environments then work without rules of their own. Only what sets the
form of a number (``\\thetable``) stays in the text, as one private character (``Store``), for the passes; two others
stand where the group of an environment of the author's own begins and ends, for nothing else shows it any more.

A condition that nobody can decide here leaves both of its texts, with private characters between them (:meth:`_Expansion.part`)
and a report entry. Which ``\if..`` words are conditions the text does not say when the template defines them; reading it once
before tells (:func:`_conditions`), and :class:`_Words` is what is known of all of them.

Not TeX, on purpose: what cannot be expanded (missing arguments, endless macros) is
reported and left visible. ``\def``, ``\let``, ``\global`` and names with ``@`` are not known here: the
source check refuses them in the text of a paper.
"""

from __future__ import annotations

import itertools
import re
import sys
from bisect import bisect_right
from collections.abc import Callable, Container, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache

from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordscan import (
    PRIVATE,
    Argument,
    Origin,
    Source,
    Store,
    between,
    grows,
    is_inside,
    read_arguments,
)
from orange_core.papers.wordtables import ALIGNED, STACKED
from orange_core.papers.wordunits import UNIT_COMMANDS, UNIT_NAMES, written_unit

__all__ = ["CHOICES", "DEFINERS", "TAKES", "Definition", "Main", "definition_at", "definitions", "expand", "read_main"]

_XPARSE_ENVIRONMENTS = frozenset({"NewDocumentEnvironment", "RenewDocumentEnvironment", "ProvideDocumentEnvironment", "DeclareDocumentEnvironment"})
_ENVIRONMENTS = _XPARSE_ENVIRONMENTS | {"newenvironment", "renewenvironment"}
_XPARSE = _XPARSE_ENVIRONMENTS | {"NewDocumentCommand", "RenewDocumentCommand", "ProvideDocumentCommand", "DeclareDocumentCommand"}
DEFINERS = _ENVIRONMENTS | _XPARSE | {
    "newcommand", "renewcommand", "providecommand", "DeclareRobustCommand", "DeclareMathOperator", "DeclarePairedDelimiter", "DeclareSIUnit",
}  # fmt: skip
# how LaTeX prints a counter: redefined it is no macro of the text, the passes read it
_NUMBER_FORMS = re.compile(r"the[A-Za-z]+|labelenumi{1,3}v?")
# defined in every paper: by LaTeX itself, or by Orange in the preamble
_LATEX = frozenset(
    "textbf textit emph texttt textrm textsc textsuperscript footnote footnotemark title author maketitle documentclass par cite ensuremath mathbf mathcal "
    "mathrm frac sqrt sum begin end section subsection subsubsection paragraph appendix label ref pageref caption item centering hspace vspace newpage "
    "clearpage mbox parbox relax empty global protect makeatletter makeatother sloppy raggedbottom flushbottom noindent small footnotesize normalsize large Large "
    "bfseries itshape em bf it dots ldots ov ovn orangeraw orangedisclosure orangedisclosuretext todo".split()
)
_COMMON = _LATEX | frozenset("citep citet url href mathbb bm boldsymbol".split())
# these fail when the name is taken: before them it was free
_NEW = frozenset({"newcommand", "NewDocumentCommand", "newenvironment", "NewDocumentEnvironment", "DeclareMathOperator"})
# conditions that end with \fi: those of TeX, and those the engine and the class of every template bring
_CONDITIONS = frozenset(
    "if ifcat ifnum ifdim ifodd ifvmode ifhmode ifmmode ifinner ifvoid ifhbox ifvbox ifx ifeof iftrue iffalse ifcase ifdefined "
    "ifcsname iffontchar ifpdf ifpdftex ifxetex ifluatex ifvtex ifPDFTeX ifXeTeX ifLuaTeX ifLuaHBTeX ifTUTeX iftwocolumn".split()
)
# conditions whose branches are arguments, the last two -> how many stand before those
CHOICES = dict.fromkeys(
    "ifthenelse ifblank notblank ifstrempty IfBlankTF IfNoValueTF IfValueTF IfBooleanTF ifbool notbool iftoggle nottoggle ifboolexpr ifboolexpe ifdef ifundef ifcsdef "
    "ifcsundef ifdefmacro ifcsmacro ifdefparam ifcsparam ifdefprefix ifcsprefix ifdefprotected ifcsprotected ifdefltxprotect ifcsltxprotect ifdefempty "
    "ifcsempty ifdefvoid ifcsvoid ifdefcounter ifcscounter ifltxcounter ifdeflength ifcslength ifdefdimen ifcsdimen ifnumodd ifrmnum iflanguage IfInteger "
    "IfDecimal".split(), 1
) | dict.fromkeys(
    "ifstrequal IfStrEq IfSubStr IfBeginWith IfEndWith IfEq ifdefstring ifcsstring ifdefequal ifcsequal ifdefstrequal ifcsstrequal ifnumequal ifnumgreater "
    "ifnumless ifdimequal ifdimgreater ifdimless ifinlist ifinlistcs xifinlist xifinlistcs".split(), 2
) | {"ifnumcomp": 3, "ifdimcomp": 3}  # fmt: skip
_TEST = re.compile(r"\s*(\\(?:not|NOT)(?![A-Za-z])\s*)?\\(equal|boolean)(?![A-Za-z])")
# \newboolean{x} and \newbool{x} are \newif\ifx, and a toggle is a switch of the same kind -> how many arguments they take
_SWITCHING = dict.fromkeys(
    "newboolean provideboolean newbool providebool booltrue boolfalse newtoggle providetoggle toggletrue togglefalse".split(), 1
) | {"setboolean": 2, "setbool": 2, "settoggle": 2}  # fmt: skip
_NUMBER = r"\s*(?:[+-]\s*)?(?:\\count\s*\d+|\\value\s*\{[^{}]*\}|\\[A-Za-z]+|\d+)"
_LENGTH = r"\s*(?:[+-]\s*)?(?:\\(?:wd|ht|dp|dimen)\s*(?:\d+|\\[A-Za-z]+)|[\d.]*\\[A-Za-z]+|[\d.]+\s*(?:pt|cm|mm|in|bp|pc|em|ex|sp))"
_NUMBER_TESTS = {name: re.compile(test) for name, test in {"ifnum": _NUMBER + r"\s*[<=>]" + _NUMBER, "ifdim": _LENGTH + r"\s*[<=>]" + _LENGTH, "ifodd": _NUMBER, "ifcase": _NUMBER}.items()}
_HOOKS = ("AtEndPreamble", "AtBeginDocument")  # in the order in which LaTeX carries them out
_GROUP_WORDS = {"bgroup": "{", "begingroup": "{", "egroup": "}", "endgroup": "}"}
_ROW_ENDS = frozenset({"tabularnewline", "endhead", "endfirsthead", "endfoot", "endlastfoot"})
# commands that no pass handles and whose argument is a group; and one whose argument is none, so that what is set in it goes on
_GROUPS = frozenset("textcolor centerline leftline rightline textsl textmd textup uline sout enquote vbox vtop".split())
_NO_GROUPS = frozenset({"texorpdfstring"})
# those of LaTeX that no pass handles either and that take no command behind them
_TAKE_NONE = frozenset(
    "newlength newsavebox sbox savebox usebox settowidth settoheight settodepth allowdisplaybreaks onecolumn twocolumn linenumbers nolinenumbers FloatBarrier balance "
    "frenchspacing nonfrenchspacing fussy leavevmode null break nobreak allowbreak tableofcontents listoffigures listoftables singlespacing onehalfspacing doublespacing "
    "normalfont normalcolor selectfont mdseries slshape scshape upshape rmfamily sffamily ttfamily rm sf tt sl sc boldmath unboldmath".split()
)
_NO_ENVIRONMENTS = frozenset({"head", "firsthead", "foot", "lastfoot", "group", "input", "csname", "note"})  # \endhead and the like end no environment
# how many arguments a command takes that may stand there without braces
TAKES = dict.fromkeys(
    "hat bar tilde dot ddot vec check breve acute grave mathring widehat widetilde overline underline overrightarrow overleftarrow overbrace underbrace "
    "mathbb mathbf mathcal mathrm mathit mathsf mathtt mathfrak mathscr bm boldsymbol pmb operatorname sqrt text textbf textit emph texttt textsc "
    "textrm textsf textnormal mbox textsuperscript textsubscript".split(), 1
) | dict.fromkeys("frac dfrac tfrac cfrac nicefrac binom dbinom tbinom overset underset stackrel".split(), 2)  # fmt: skip
# the same in the specification of a table
_COLUMN_TAKES = dict.fromkeys("><@!pmb", 1) | dict.fromkeys("*wW", 2)
# merged cells and the shapes of their arguments
_MERGES = {"multicolumn": "mmm", "multirow": "oaoaom"}
# no space prints behind these: what follows starts a row or a line
_NO_SPACE = frozenset(
    "tabularnewline hline hdashline toprule midrule bottomrule addlinespace endhead endfirsthead endfoot endlastfoot par newline item noindent centering raggedright "
    "raggedleft arraybackslash".split()
)
# environments of LaTeX without an argument in braces, which a group may follow
_NO_ARGUMENTS = frozenset(
    "abstract align center description displaymath document enumerate eqnarray equation figure flalign flushleft flushright gather itemize math multline proof quotation "
    "quote sloppypar small table titlepage verse".split()
)
_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_TABLES = frozenset({"tabular", "tabular*", "tabularx", "longtable", "longtable*", "array"})
_CHARACTERS = frozenset({"bgroup", "egroup", "sp", "sb", "tabularnewline"})  # words that mean a character or \\
_LEAVE = "\U000dffff"  # stands behind the end part of an environment: its group ends there
_STOP = "\U000dfffe"  # between a control word that ends a body and a space of the text: that space prints
_COMPARED = re.compile(rf"{_STOP}*(\\(?:[A-Za-z]+|.)|\s+|[^\s\\])", re.S)  # a token that \ifx looks at
_LINE_START = re.compile(r"(?:^|\n)[ \t]*$")
_WIDE = "[\u2e80-\u9fff\uff00-\uff60—…]"
_TOKEN = re.compile(r"\\([A-Za-z]+)|\\.|[{}&]|" + PRIVATE.pattern, re.S)  # the last two of the private ones are _STOP and _LEAVE
_WORD = re.compile(r"\\([A-Za-z]+)")
_IF = re.compile(r"\\(if(?!f(?![A-Za-z]))[A-Za-z]+)")  # \ifshort of a class, not \iff
_OWN_IF = re.compile(r"\\(?:" + "|".join(DEFINERS) + r")\s*\*?\s*\{?\s*\\(if[A-Za-z]+)")  # a macro with the name of a condition
_NEW_IF = re.compile(r"\\(?:newif\s*\{?\s*\\if|(?:new|provide)bool(?:ean)?\s*\{\s*)([A-Za-z]+)")
_NAMED = {"newif": 1, "ifdefined": 1, "ifdef": 1, "ifundef": 1, "ifx": 2}  # so many tokens behind it are only named, not run
_ONE_NAMED = re.compile(r"\s*\{?\s*(?:\\(?:[A-Za-z]+|.)|#\d|[^\\])?", re.S)
_ASKS = re.compile(r"\\(?:ifdefined|undefined|ifdef|ifundef)(?![A-Za-z])")  # whether a name is free
_AFTER_WORD = re.compile(r"[ \t]*(?:\n(?![ \t]*\n)[ \t]*)?")  # what TeX skips after a control word
# what stands in the braces of these is the name of something else, or known here; with those Orange handles, no other command may set a switch of that name
_NAMES = frozenset(
    "eqref pageref cref autoref input include includegraphics documentclass LoadClass usepackage RequirePackage PassOptionsToPackage PassOptionsToClass DeclareOption "
    "ExecuteOptions chapter date bibliography bibliographystyle pagestyle thispagestyle newcounter setcounter addtocounter newtheorem boolean ifbool notbool iftoggle nottoggle".split()
)  # fmt: skip
_COMMAND = re.compile(r"\\([A-Za-z@]+)\*?")
_BROUGHT = re.compile(r"\\(?:csname|(?:@name|cs)[a-z]*def|cslet|[A-Za-z]*nvironment)\*?\s*\{?\s*([A-Za-z]+)(?![A-Za-z@])|\\([A-Za-z@]+)")  # \x, \csname x, \csdef{x}
_ALONE = re.compile(r"(?:^|[,=/]\s*\{?)\s*([^\s,=/{}\\]+)(?=\s*\}?\s*(?:$|[,=/]))")  # a word that is an argument, or a key or a value in one
_ONE_IF = re.compile(r"\s*\\(if[A-Za-z]+)\s*")
_ONE_CHARACTER = re.compile("[A-Za-z0-9]")
_ONE_WORD = re.compile(r"\{\s*([A-Za-z]+)\s*\}")
_OF_TEX = frozenset({"glyphtounicode"})  # what a main file reads that no template brings and that sets no switch
_MAX_NESTING = 60
_MAX_INSERTED = 1_000_000
_DEEPEST = 20  # forms of numbers in one another
_NO_XSPACE = (*"{}~.!,:;?/')-\n", _STOP, "\\/", "\\ ", "\\@", "\\footnote")


@dataclass
class Definition:
    command: str
    name: str
    start: int
    end: int
    args: int = 0
    default: str | None = None
    body: str = ""
    end_body: str = ""  # of an environment
    foreign: bool = False  # arguments of a kind not read here
    star: str = ""


def definition_at(text: str, i: int) -> Definition | None:
    """The macro or environment definition that starts with the control word at ``i``."""
    word = _WORD.match(text, i)
    if word is None or word[1] not in DEFINERS:
        return None
    command, at = word[1], skip_space(text, word.end())
    star = "*" if text.startswith("*", at) else ""
    at = skip_space(text, read_arguments(text, at, "*o")[1])  # type: ignore[index]
    group, bare = read_group(text, at), _WORD.match(text, at)
    if group is None and bare is None:
        return None
    name, at = group or (bare[1], bare.end())  # type: ignore[index, union-attr]
    found = Definition(command, name.strip().removeprefix("\\"), i, at, star=star)
    if command in _XPARSE:
        spec = read_group(text, skip_space(text, at))
        if spec is None:
            return None
        plain = re.fullmatch(r"\s*(?:O\s*\{([^{}]*)\}\s*)?((?:m\s*)*)", spec[0])
        at = spec[1]
        if plain is None:
            found.foreign = True
        else:
            found.default, found.args = plain[1], plain[2].count("m") + (plain[1] is not None)
    else:
        count = read_group(text, skip_space(text, at), "[")
        if count is not None:
            found.args, at = int(count[0]) if count[0].strip().isdecimal() else 0, count[1]
            default = read_group(text, skip_space(text, at), "[")
            if default is not None:
                found.default, at = default
    bodies: list[str] = []
    for _ in range(2 if command in _ENVIRONMENTS or command == "DeclarePairedDelimiter" else 1):
        body = _taken(text, at, 1)
        if body is None:
            return None
        bodies += body[0]
        at = body[1]
    found.body, found.end_body, found.end = bodies[0], bodies[-1] if len(bodies) > 1 else "", at
    if command == "DeclareMathOperator":
        found.body = "\\operatorname" + star + "{" + found.body + "}"
    elif command == "DeclarePairedDelimiter":  # in Word they grow with what they enclose
        found.body, found.args = "\\left" + bodies[0] + " #1\\right" + bodies[1], 1
    return found


def definitions(text: str) -> list[Definition]:
    """Every definition of ``text``, in order; those inside the body of another one are not listed."""
    out: list[Definition] = []
    i = 0
    while (word := _TOKEN.search(text, i)) is not None:
        found = definition_at(text, word.start()) if word[1] in DEFINERS else None
        i = word.end() if found is None else found.end
        if found is not None:
            out.append(found)
    return out


def _words(d: Definition) -> set[str]:
    """The control words of ``d``, but not those it defines itself."""
    return {word[1] for word in _TOKEN.finditer(d.body) if word[1]} - {inner.name for inner in definitions(d.body)}


def _joined(pieces: list[str], space: str = "") -> str:
    r"""``space``: what stands between a control word and a word behind a space, which prints. Anything else may be its argument."""
    out = ""
    for piece in pieces:
        if space and piece[:1].isspace() and (piece.isspace() or piece.lstrip()[0].isalnum()) and grows(out.rstrip(), "a"):
            out = out.rstrip() + space  # a space behind the word itself is none
        out += " " + piece if grows(out, piece) else piece
    return out


def _branches(text: str, names: Container[str], start: int = 0, end: int = sys.maxsize, skipped: Callable[[str], bool] | None = None) -> Iterator[re.Match[str]]:
    r"""The words of ``text`` that open (those of ``names``), divide or end a condition. ``skipped``: of a branch TeX passes over, whether a word that is only
    named (``\ifdefined\ifb``) is a condition there: it opens one, too."""
    while (word := _TOKEN.search(text, start, end)) is not None:
        start = word.end()
        if word[1] in names or word[1] in ("else", "or", "fi"):
            yield word
        for _ in range(_NAMED.get(word[1], 0)):
            after = _ONE_NAMED.match(text, start).end()  # type: ignore[union-attr]
            if skipped and (named := _WORD.search(text, start, after)) is not None and skipped(named[1]):
                yield named
            start = after


def _taken(text: str, i: int, count: int) -> tuple[list[str], int] | None:
    """``count`` arguments at ``i`` and their end; without braces one is a single token."""
    out: list[str] = []
    while len(out) < count:
        at = skip_space(text, i)
        at = skip_space(text, at + 1) if text.startswith(_STOP, at) else at
        group = read_group(text, at)
        token = re.compile(r"(?!\\(?:begin|end|par|else|or|fi)(?![A-Za-z]))(?:\\(?:[A-Za-z]+|.)|[^\s{}\\])").match(text, at)
        if text.count("\n", i, at) > 1 or (group is None and token is None):
            return None
        out.append(token[0] if group is None else group[0])  # type: ignore[index]
        i = token.end() if group is None else group[1]  # type: ignore[union-attr]
    return out, i


@dataclass
class _Group:
    kind: str  # "{", "cell" or the name of an environment
    place: Origin = (None, None)
    end_body: str | None = None  # of an own environment
    command: int | None = None  # begun by its command: where that stands in ``out``
    around: str = ""  # the environment such a command stands in: LaTeX goes on with a list by that name
    saved: dict[tuple[str, str], object] = field(default_factory=dict)  # what stood there before
    unsure: bool = False  # an argument of a command that is not known here, or begun in a branch LaTeX may not take: whether what is set in it holds in it nobody can tell
    lines: bool = False  # a table with a \centering or the like, behind which a \\ may end a line of its cell only
    format: int = -1  # so many characters are behind the column format of this table or cell, or behind the arguments of this environment


@dataclass
class _Condition:
    known: bool
    token: str
    depth: int = 0  # so many groups are around it
    divided: bool = False  # it had its \else


@dataclass
class _Words:
    r"""The ``\if..`` words of a text, and the names it asks for."""

    ends: frozenset[str]  # these end with \fi
    others: frozenset[str] = frozenset()  # of a package or the class: whether they do is not known or, of those among ``ends``, not certain
    free: frozenset[str] = frozenset()  # names that nothing has before the paper defines them


@dataclass
class Main:
    """What the main file leaves for the sections."""

    text: str = ""  # what LaTeX carries out before the first section, with its macros expanded and the hooks where the document begins
    known: dict[tuple[str, str], object] = field(default_factory=dict)  # its switches; (None,): nobody knows how one is set
    macros: dict[str, Definition] = field(default_factory=dict)  # those it defines
    sure: set[str] = field(default_factory=set)  # those of them that nothing else may have given another text
    maybe: set[str] = field(default_factory=set)  # names it uses or defines in a way that is not followed (a condition, \\def), and those in other files of the template
    named: set[str] = field(default_factory=set)  # these and those in the text of its macros and in other files: each may be defined anew there
    later: dict[tuple[str, str], set[str]] = field(default_factory=dict)  # what it or a macro of the template may set a switch to behind the first section, as ``_said`` has it
    handed: set[str] = field(default_factory=set)  # the names of switches a command that is not known may set or keep for later: nobody knows how one of that name is set
    written: str = ""  # as it is written


def expand(source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None], main: Main | None = None) -> Source:
    """``source`` with its macros expanded. ``handled``: the commands Orange rewrites itself, which are known to be
    defined; ``report``: called with a token that could not be read as TeX does, its place and the code of the entry;
    ``main``: the main file, whose switches hold in ``source``."""
    main = main or Main()
    words = _conditions(source, handled, main)
    entries: list[tuple[str, Origin, str]] = []
    while True:
        entries.clear()
        reading = _Expansion(source, handled, lambda *entry: entries.append(entry), main, words)
        out = reading.run()
        handed = (reading.handed | _handed_on(out.text, reading.defined)) & reading.switches - main.handed if reading.switches else None
        if not handed:
            break
        known = {key: (None,) if _named(key) in handed else value for key, value in main.known.items()}
        main = replace(main, known=known, handed=main.handed | handed)  # the text tells it only when it is read: once more, with these not known
    for entry in entries:
        report(*entry)
    return out


def _conditions(source: Source, handled: frozenset[str], main: Main, *, is_main: bool = False) -> _Words:
    r"""The conditions of TeX and the switches the paper or its main file declares are certain. Another ``\if..`` word is one, of the class or a package,
    when an ``\else`` or a ``\fi`` is left over without it. A macro can bring those, so the text is expanded for it, as often as there are such words;
    one that is no condition takes its texts as arguments (``\ifmine{A}{B}``)."""
    text = source.text
    ends = _CONDITIONS | {"if" + name for name in _NEW_IF.findall(text)} | {name for kind, name in main.known if kind == "switch"}
    others = frozenset(_IF.findall(text)) - ends - CHOICES.keys() - main.macros.keys() - set(_OWN_IF.findall(text))
    doubtful: frozenset[str] = frozenset()
    while others or _ASKS.search(text) is not None:
        trial = _Expansion(Source(text, source.lines, Store(source.store.items[:])), handled, lambda *_: None, main, _Words(ends, others), trial=True, is_main=is_main)
        trial.run()
        if trial.found is None:
            return _Words(ends, others | doubtful, frozenset(trial.free))
        name, texts = trial.found
        ends, others = ends | {name}, others - {name}
        doubtful |= {name} if texts else set()
    return _Words(ends, doubtful)


def _named(key: tuple[str, str]) -> str:
    r"""The name of a switch as commands take it: ``anon`` of ``\ifanon``."""
    return key[1].removeprefix("if") if key[0] == "switch" else key[1]


@lru_cache(maxsize=256)
def _said(text: str, name: str) -> frozenset[str]:
    r"""What the commands of ``text`` may set a switch to, carried out or not: ``"true"``, ``"false"``, or ``"?"`` where that is not a word
    (``\setbool{anon}{\x}``, ``\csname anon#1\endcsname``), or a command defines one of its words (``\let\ifanon\x``, ``\cslet{anontrue}{\x}``)."""
    plain = re.escape(name)
    given = rf"\s*\{{\s*(?:{plain}|#\d|\\[A-Za-z@]+)\s*\}}"
    value = "((?i:true|false))"
    ways = (
        rf"(?:(?<![A-Za-z@]){plain}|#\d|\\csname\s*\\[A-Za-z@]+\s*){value}(?![A-Za-z@])", rf"(?:bool|toggle){value}{given}",
        rf"set(?:bool(?:ean)?|toggle){given}(?:\s*\{{\s*{value})?", rf"\\csname\s*{plain}\s*(?:#|\\(?!endcsname))",
        rf"\\(?!if|undefined)[A-Za-z@_:]*(?:let(?!ter)|def|ommand|Copy|cs_g?set)[A-Za-z@_:]*\s*\{{?\s*\\?(?:csname\s*)?(?:if{plain}|{plain}(?:true|false))(?![A-Za-z@])",
    )  # fmt: skip
    return frozenset((found[1] or found[2] or found[3] or "?").lower() for found in re.finditer("|".join(ways), text))


def _handed_on(text: str, known: frozenset[str]) -> set[str]:
    r"""The words that the commands of ``text`` get which are not ``known``: each may be a switch they set (``\pgfkeys{/v/anon=true}``, ``\csuse{toggletrue}{anon}``,
    ``\csletcs{ifanon}{iftrue}``)."""
    known = known | _NAMES | _GROUPS | DEFINERS | TAKES.keys() | _SWITCHING.keys()
    out: set[str] = set()
    for command in _COMMAND.finditer(text):
        i = command.end()
        while command[1] not in known and (at := skip_space(text, i)) < len(text) and text[at] in "{[" and (group := read_group(text, at, text[at])) is not None:
            i = group[1]
            out.update(_ALONE.findall(group[0]))
    return out | {re.sub("^if|(?:true|false)$", "", word) for word in out}


def _brought(text: str) -> set[str]:
    """The commands that ``text``, another file of the template, names: each may be defined there."""
    switches = _NEW_IF.findall(text)
    return {one or two for one, two in _BROUGHT.findall(text)} | {name for x in switches for name in (f"if{x}", f"{x}true", f"{x}false")}


def _known(text: str, key: tuple[str, str], value: object) -> object:
    """``value`` of a switch, unless a command of ``text`` says something else."""
    return value if value in ((True,), (False,)) and _said(text, _named(key)) <= {str(value[0]).lower()} else (None,)  # type: ignore[index]


def read_main(main: str, store: Store, files: Mapping[str, str] | None = None) -> Main:
    """The main file, without comments, and the ``files`` it can read. A switch is known when it is set the same way at every ``\\input`` and at the end,
    and no command says something else that stands where nobody can tell whether LaTeX carries it out, or in another file, and no file is read that is
    not among them; a macro when it is defined the same way at all of these places."""
    if "\\begin{document}" not in main:
        main += "\\begin{document}"
    source = Source.of(PRIVATE.sub("", main), None, store)
    brought = set().union(*map(_brought, (files or {}).values()))
    others = Main(named=brought)  # a file of the template may define these anew
    reading = _Expansion(source, frozenset(), lambda *_: None, others, _conditions(source, frozenset(), others, is_main=True), is_main=True)
    text = reading.run().text
    places = [*reading.inputs, reading.known]
    found = Main(text if reading.front is None else reading.front, written=main)
    left = "\n".join([text, *(files or {}).values()])  # what is not carried out
    written = main + "\n" + left
    found.handed = reading.handed | _handed_on(left, reading.defined)
    defined = definitions(main)
    bodies = "\n".join([left, *(d.body for d in defined)])
    given = {name.removeprefix("./").removesuffix(".tex") for name in re.findall(r"\\(?:input|include|InputIfFileExists)(?![A-Za-z])\s*\{?\s*([^\s{}]+)", main)}
    unread = files is not None and given - {name.removesuffix(".tex") for name in files} - _OF_TEX
    for key, value in reading.known.items():
        kind, name = key
        same = all(known.get(key) == value and known.get(("unsure", name)) not in ("name", "name!") for known in places)
        if kind == "macro" and same and isinstance(value, Definition):
            found.macros[name] = value
        elif kind in ("switch", "toggle"):
            found.known[key] = _known(written, key, value if same and not unread and _named(key) not in found.handed else None)
            found.later[key] = reading.later.get(key, set()) | _said(bodies, _named(key))
    switches = {name for kind, name in reading.known if kind == "switch"}
    used = {d.name for d in defined} | set(_WORD.findall(main)) - switches
    certain = {name for name in found.macros if not reading.known.get(("unsure", name))}
    found.maybe = used - found.macros.keys() | brought - certain - switches | {name for kind, name in reading.known if kind == "unsure" and reading.may_lack(name)}
    found.named = found.maybe | set(_WORD.findall(bodies))
    found.sure = set() if unread else certain - found.named
    return found


class _Expansion:
    def __init__(self, source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None], main: Main, words: _Words, *,
                 trial: bool = False, is_main: bool = False) -> None:  # fmt: skip
        self.source, self.defined = source, handled | _COMMON
        self.words, self.trial, self.is_main = words, trial, is_main
        # of a trial: the words of a package read so far, and whether they may take their texts as arguments; the one that is a condition, where reading stops; ``_Words.free``
        self.met: list[tuple[str, bool]] = []
        self.found: tuple[str, bool] | None = None
        self.free: set[str] = set()
        self.text = source.text
        self.at = 0  # everything before it is written
        self.original = len(source.text)  # so many characters at the end of ``text`` are the paper's own
        self.starts = [0, *(m.end() for m in re.finditer("\n", source.text))]
        self.here = (0, 0)  # the first and the last line of the use whose replacement is being read
        self.out: list[str] = []
        self.tail = ""
        self.lines: list[Origin] = [source.lines[0]]
        self.groups: list[_Group] = []
        self.conditions: list[_Condition] = []
        # in force: "macro", "env", "switch", "toggle", "type", and "unsure" for a macro that something may have defined of which nobody can tell whether it is run:
        # "name", when it may not be there at all, or "text", when it may have another one; with a "!" when there is an entry for it
        self.known: dict[tuple[str, str], object] = {("macro", "empty"): Definition("newcommand", "empty", 0, 0), **main.known}
        self.main = main
        self.switches = set(map(_named, main.known))  # those in use
        # of the main file while it is read: what waits for \begin{document}, what is known at each \input behind that, and the text before the first one
        self.hooks: dict[str, list[str]] = {name: [] for name in _HOOKS}
        self.later: dict[tuple[str, str], set[str]] = {}
        self.inputs: list[dict[tuple[str, str], object]] = []
        self.front: str | None = None
        self.begun_document = False
        self.open: list[int] = []  # characters behind each replacement that is being read
        self.budget = _MAX_INSERTED
        self.endless: dict[str, bool] = {}
        self.reported: set[tuple[Origin, str, int]] = set()
        self._report = report
        self.within = 0  # in the forms of so many numbers
        self.argument = -1  # so many characters are behind the last argument of an unknown command
        self.named = -1  # and behind the last macro that such a command may have taken without braces
        self.handed = set(main.handed)
        self.ahead = -1, ""  # so many are left at the format of a \multicolumn whose count is being read, or at the lines of a \makecell, and which of them
        # \X .. \endX is \begin{X} .. \end{X}: \newenvironment{mine}{\small\theorem}{\endtheorem}
        named = re.findall(r"\\(?:newtheorem|newenvironment)\*?\s*\{\s*([A-Za-z]+)\s*\}", source.text)
        self.by_command = set(re.findall(r"\\end([A-Za-z]+)", source.text)) - (_NO_ENVIRONMENTS - set(named))

    # ---- the text

    def line(self, at: int) -> int:
        """The line of the paper ``at`` comes from. The line ends of a replacement are those of the arguments."""
        rest = len(self.text) - at
        if rest > self.original:
            return min(self.here[0] + self.text.count("\n", 0, at), self.here[1])
        return bisect_right(self.starts, len(self.source.text) - rest) - 1

    def place(self, at: int) -> Origin:
        return self.source.lines[self.line(at)]

    def write(self, end: int) -> None:
        """Everything up to ``end`` is done."""
        piece = self.text[self.at : end]
        if not piece:
            return
        piece = between(self.tail, piece) + piece
        if _LINE_START.search(self.tail):
            self.lines[-1] = self.place(self.at)
        shift = end - len(piece)
        self.lines.extend(self.place(shift + m.end()) for m in re.finditer("\n", piece))
        self.out.append(piece)
        self.tail = (self.tail + piece)[-200:]
        self.at = end

    def drop(self, start: int, end: int) -> int:
        """``text[start:end]`` prints nothing; a line it leaves empty goes with it."""
        self.write(start)
        if _LINE_START.search(self.tail) and (blank := re.compile(r"[ \t]*\n").match(self.text, end)) is not None:
            end = blank.end()
        self.at = end
        return end

    def drop_word(self, start: int, end: int) -> int:
        """As :meth:`drop`, for a control word: TeX skips the space after it."""
        return self.drop(start, _AFTER_WORD.match(self.text, end).end())  # type: ignore[union-attr]

    def put(self, start: int, end: int, new: str) -> int:
        """Read ``new`` in place of ``text[start:end]``."""
        self.write(start)
        rest = len(self.text) - end
        inserted = len(self.text) - start > self.original
        self.here = self.line(start), max(self.line(end), self.here[1] if inserted else 0)
        self.original = min(self.original, rest)
        while self.open and self.open[-1] > rest:
            self.open.pop()
        self.open.append(rest)
        self.budget -= len(new) + 1
        if grows(new, self.text[end : end + 1]):
            new += " "
        elif self.text[end : end + 1].isspace() and grows(new, "a"):
            new += _STOP
        self.text, self.at = new + self.text[end:], 0
        if not new.strip(" " + _LEAVE):
            self.drop(0, len(new) if _LEAVE not in new else 0)
        return self.at

    def report(self, token: str, at: int, code: str = "macro_not_expanded") -> None:
        key = (self.place(at), token, max(len(self.text) - at, self.original))
        if key not in self.reported:
            self.reported.add(key)
            self._report(token, key[0], code)

    def lone(self, start: int, end: int) -> int:
        """What ends a group that is not open, for it began in a branch that is gone: pandoc would stop there."""
        self.report(self.text[start:end], start, "command_skipped")
        return self.drop(start, end)

    # ---- what is in force

    def hand_over(self, name: str, start: int, end: int) -> None:
        r"""The macro ``name`` is used in ``text[start:end]``. A command that is not known here may take it there and change it (``\appto\who{x}``,
        ``\StrLeft{abc}{1}[\who]``): then no test on it is decided from here on. The command has an entry of its own."""
        before = self.before(start)
        bracket = before.rfind("[")
        at = bracket if bracket > before.rfind("]") else len(before.rstrip("{=\n\t "))  # where the [..] or {..} begins that it stands in
        taker = self.taker(before) or ("?" if self.named == len(self.text) - start or self.is_argument(start) else "")
        if not taker and before[at:].strip():
            taker = self.taker(before[:at]) or ("?" if self.is_argument(start - len(before) + at) else "")
        if taker or (self.groups and self.groups[-1].kind == "{" and self.groups[-1].unsure):
            self.named = len(self.text) - end
            self.changed(name, lacks=self.is_main or "undef" in taker)

    def unread(self, d: Definition, start: int) -> None:
        """``d`` is used at ``start`` and not expanded: what its text sets or defines is not certain from here on."""
        for key in [key for name in self.switches for key in (("switch", "if" + name), ("toggle", name)) if key in self.known]:
            if _said(d.body, _named(key)) - {str(self.known[key][0]).lower()}:  # type: ignore[index]
                self.turn(key, (None,), start)
        for word in set(_WORD.findall(d.body)):
            if ("macro", word) in self.known:
                self.changed(word)

    def changed(self, name: str, *, lacks: bool = False) -> None:
        """Something else may have defined the macro ``name`` or, when it ``lacks``, taken it away, perhaps also behind this group. Its use needs no entry for that."""
        key = ("unsure", name)
        old = str(self.known.get(key) or "!")
        new = ("name" if lacks or "name" in old else "text") + "!" * old.endswith("!")
        if new != old:
            self.known[key] = new
            for group in self.groups:
                group.saved.pop(key, None)

    def set(self, kind: str, name: str, value: object, level: int | None = None) -> None:
        """``level``: of the group to whose end that holds, when it is not the innermost one."""
        key = (kind, name)
        if self.groups:
            level = len(self.groups) - 1 if level is None else level
            before = [group.saved.pop(key) for group in self.groups[level + 1 :] if key in group.saved]
            self.groups[level].saved.setdefault(key, before[0] if before else self.known.get(key))
        self.known[key] = value
        self.endless.clear()

    def leave(self, kind: str) -> _Group | None:
        """End the innermost group of ``kind`` and all inside it."""
        if not any(group.kind == kind for group in self.groups):
            return None
        certain = max((c.depth for c in self.conditions if not c.known), default=0) if self.conditions else 0  # a group from outside of a branch LaTeX may not take
        while True:
            group = self.groups.pop()
            if group.command is not None:  # \center .. \endcenter is none: what is set in it goes on
                for key, value in group.saved.items() if self.groups else ():
                    self.groups[-1].saved.setdefault(key, value)
                group.saved = {}
            for key, value in group.saved.items():
                if value is None:
                    self.known.pop(key, None)
                else:
                    self.known[key] = value
                self.endless.clear()
            for what, name in group.saved if group.unsure or len(self.groups) < certain else ():
                if what in ("macro", "env"):
                    self.doubt(name)
                elif what in ("switch", "toggle") and (what, name) in self.known:
                    self.set(what, name, (None,))
            if group.kind == kind:
                return group

    def doubt(self, name: str, level: int | None = None) -> None:
        """Something may have defined ``name`` here."""
        there = ("macro", name) in self.known or ("env", name) in self.known
        self.set("unsure", name, "text" if there and not self.may_lack(name) else "name", level)

    def first_use(self, name: str, token: str, start: int) -> None:
        """An entry where ``name`` is used, which something else may have defined: one is enough."""
        if (unsure := self.known.get(("unsure", name))) in ("name", "text"):
            self.report(token, start)
            self.set("unsure", name, f"{unsure}!")

    def may_lack(self, name: str | None) -> bool:
        return self.known.get(("unsure", name)) in ("name", "name!")  # type: ignore[comparison-overlap]

    def define(self, d: Definition, start: int) -> str:
        """``d``, which stands at ``start``, holds from here on: ``"gone"``, or ``"kept"`` when a pass or the reader needs it. A ``\\provide..`` leaves what is
        defined before it, also where Orange does not see that: then the name is defined, but its text is not certain."""
        known = ("macro", d.name) in self.known or ("env", d.name) in self.known
        switch, provides = d.name if ("switch", d.name) in self.known else self.switch(d.name), d.command.lower().startswith("provide")
        if provides and (known or switch is not None or d.name in self.defined):
            return "gone"
        if switch is not None:  # \renewcommand{\anontrue}{}
            self.handed.add(_named(("switch", switch)))
            self.turn(("switch", switch), (None,), start)
        if d.command == "renewcommand" and not known and _NUMBER_FORMS.fullmatch(d.name):
            return "kept"
        level = self.astray(start)
        if not self.decided or level is not None:
            self.doubt(d.name, level)
        elif provides and d.name not in self.main.sure:
            self.set("unsure", d.name, "text" if d.name in self.main.maybe else "text!")
        elif d.name in self.main.named or ("unsure", d.name) in self.known:
            self.set("unsure", d.name, "text!" if d.name in self.main.named else "")
        d = self.main.macros.get(d.name, d) if provides else d
        self.set("env" if d.command in _ENVIRONMENTS else "macro", d.name, d, level)
        if d.command in _NEW and not self.conditions and not self.open and all(group.kind != "{" for group in self.groups):  # else it proves nothing: \ifdef{\x}{}{\newcommand{\x}{}}
            self.free.add(d.name)
        return "kept" if d.foreign and d.command not in _ENVIRONMENTS else "gone"

    def is_endless(self, name: str) -> bool:
        if name not in self.endless:
            seen: set[str] = set()
            todo = [name]
            while todo:
                d = self.known.get(("macro", todo.pop()))
                for word in _words(d) - seen if isinstance(d, Definition) else ():
                    seen.add(word)
                    todo.append(word)
            self.endless[name] = name in seen
        return self.endless[name]

    # ---- reading

    def run(self) -> Source:
        i = 0
        while self.found is None and (found := _TOKEN.search(self.text, i)) is not None:
            i = self.token(found)
        self.write(len(self.text))
        return Source("".join(self.out), self.lines, self.source.store)

    def token(self, found: re.Match[str]) -> int:
        """Deal with one token; the result is where reading goes on."""
        start, end, name = found.start(), found.end(), found[1]
        while self.open and len(self.text) - start <= self.open[-1]:
            self.open.pop()
        for group in self.groups[-2:]:
            if group.format >= len(self.text) - start:  # behind it, where a macro may make the text longer
                group.format = -1
        if name is None or name in _ROW_ENDS:
            ahead = self.ahead[1] if found[0] == "{" and len(self.text) - start == self.ahead[0] else ""
            if ahead == "format":
                self.ahead = -1, ""
                return self.table_format(read_arguments(self.text, start, "m")[0][0], self.groups[-1:])  # type: ignore[index,arg-type]
            if found[0] == "{":
                self.groups.append(_Group("{", self.place(start), unsure=self.is_argument(start)))
                if self.groups[-1].unsure and (word := _ONE_WORD.match(self.text, start)) is not None and ("macro", word[1]) in self.known:  # \csappto{who}{x}
                    self.hand_over(word[1], end, end)
                if ahead == "lines":
                    self.groups.append(_Group("cell"))
            elif found[0] == "}":
                if self.groups and self.groups[-1].kind != "{" and (missing := self.missing("{", start)) is not None:
                    return missing
                group = self.leave("{")
                if group is None:
                    return self.lone(start, end)
                if group.unsure:
                    self.argument = len(self.text) - end
            elif found[0] == _LEAVE:
                if (missing := self.missing("env end", start)) is not None:
                    return missing
                self.leave("env end")
                return self.put(start, end, self.source.store.mark("group", "end")) + 1
            elif found[0] == _STOP:
                self.write(start)
                word = re.search(r"\\([A-Za-z]+)$", self.tail) if grows(self.tail, "a") else None
                self.text = ("" if word is None or word[1] in TAKES or word[1] in _NO_SPACE else "{}") + self.text[end:]
                self.at = 0
                return 0
            elif (name or found[0] in ("&", "\\\\")) and self.groups and self.groups[-1].kind == "cell":
                self.groups[-1].unsure |= found[0] == "\\\\" and self.groups[-2].lines
                self.leave("cell")
                self.groups.append(_Group("cell"))
            elif found[0] > "\\" and self.waits(found[0]):
                return self.put(start, end, self.source.store.written(found[0]))
            return end
        if name in _GROUP_WORDS:
            brace = _GROUP_WORDS[name]
            if brace == "{":
                self.groups.append(_Group("{", self.place(start)))
            return self.put(start, _AFTER_WORD.match(self.text, end).end(), brace) + (brace == "{")  # type: ignore[union-attr]
        if name in DEFINERS and (d := definition_at(self.text, start)) is not None:
            if d.name in ("figurename", "tablename"):  # the captions have Orange's names
                self.report("\\" + name + "{\\" + d.name + "}", start, "command_skipped")
            if self.define(d, start) == "gone":
                return self.drop(start, d.end)
            text = self.text[start : d.end] if d.foreign else "\\renewcommand{\\" + d.name + "}{" + self.form(d, start) + "}"
            kept = self.source.store.put("definition", Source(text, [self.place(start)] * (text.count("\n") + 1), self.source.store))
            return self.put(start, d.end, kept) + 1
        if name == "expandafter":
            return self.expand_after(start, end)
        if self.groups and name in ALIGNED and (table := next((group for group in reversed(self.groups) if group.kind in _TABLES), None)) is not None:
            table.lines = True
        if name == "newcolumntype":
            return self.column_type(start, end)
        if name == "unless" and (word := re.compile(r"\s*\\(if[A-Za-z]*)").match(self.text, end)) is not None and word[1] in self.words.ends:
            return self.condition(self.drop(start, word.start(1) - 1), word.end(), word[1], unless=True)
        if name == "newif" or name in self.words.ends or name in ("else", "or", "fi") or self.switch(name) is not None:
            return self.condition(start, end, name)
        if name in _SWITCHING and (given := _taken(self.text, end, _SWITCHING[name])) is not None:
            readable = self.set_switch(start, name, *given[0])
            return self.drop(start, given[1]) if readable else end
        if name in ("begin", "end"):
            return self.environment(start, end, name)
        if self.is_main and name in ("input", "include") and self.begun_document:
            if self.front is None:
                self.front = "".join(self.out) + self.text[self.at : start]
            self.inputs.append(dict(self.known))
            return end
        if self.is_main and name in _HOOKS and self.decided and (given := _taken(self.text, end, 1)) is not None:
            if self.begun_document:  # too late to wait
                return self.put(start, given[1], given[0][0])
            self.hooks[name].append(given[0][0])
            return self.drop(start, given[1])
        if name in _MERGES:
            end = self.with_braces(end, _MERGES[name])
            if name == "multicolumn" and (arguments := read_arguments(self.text, end, "mm")) is not None:
                self.ahead = len(self.text) - arguments[0][1].start, "format"  # type: ignore[union-attr]
            return end
        if name in STACKED and ("macro", name) not in self.known and (arguments := read_arguments(self.text, end, STACKED[name])) is not None:
            self.ahead = len(self.text) - arguments[0][-1].start, "lines"  # type: ignore[union-attr]
            return end
        if name == "includegraphics":
            return self.picture_options(end)
        d = self.known.get(("macro", name))
        if d is None and name in self.by_command:
            if ("env", name) in self.known:
                return self.begin(name, start, end, len(self.out))
            self.write(start)
            self.write(end)
            around = next((group.kind for group in reversed(self.groups) if group.kind not in ("{", "cell", "env end")), "document")
            return self.begun(name, end, _Group(name, self.place(start), command=len(self.out) - 1, around=around))
        if d is None and name[:3] == "end" and any(group.kind == name[3:] for group in self.groups):
            return self.put(start, end, "\\end{" + name[3:] + "}")
        if self.trial and name in self.words.others:
            self.met.append((name, self.branched(name, end) > 0))
        if d is None and (count := self.branched(name, end)) and (given := _taken(self.text, read_arguments(self.text, end, "*o" if name in CHOICES else "")[1], count)) is not None:  # type: ignore[index]
            *tested, one, two = given[0]
            if (value := self.choose(name, tested, start)) is not None:
                return self.put(start, given[1], one if value else two)
            self.open_condition(name, start)  # it goes on like \ifnum: both branches are to be seen
            return self.put(start, given[1], self.part("if", start, end) + one + "\\else" + _STOP + two + "\\fi" + _STOP) + 1
        if name == "xspace" and d is None:
            follows = _AFTER_WORD.match(self.text, end).end()  # type: ignore[union-attr]
            space = Source("\\xspace", [self.place(start)], self.source.store)  # none in a formula: what is one is not known yet
            return self.put(start, follows, "" if self.text.startswith(_NO_XSPACE, follows) else self.source.store.put("xspace", space))
        if not isinstance(d, Definition):
            if isinstance(do := self.known.get(("macro", "do")), Definition) and self.taker(self.before(end)):  # \docsvlist{a,b} runs it
                self.unread(do, start)
            return self.unit(start, end, name) if name in UNIT_COMMANDS else self.braced(end, name) if name in TAKES else end
        if d.foreign:
            self.report("\\" + name, start)
            self.unread(d, start)
            return end
        arguments = self.arguments(d, end)
        if arguments is None or self.is_endless(name) or len(self.open) >= _MAX_NESTING or self.budget <= 0:
            self.report("\\" + name, start)
            self.unread(d, start)
            shown = "\\texttt{\\textbackslash{}" + name + "}"
            return self.put(start, end, shown) + len(shown)
        if self.known.get(("unsure", name)) and (test := _ONE_IF.fullmatch(d.body)) is not None and test[1] in self.words.ends:  # \providecommand{\blind}{\iffalse}
            self.open_condition(name, start)
            return self.marked("if", start, arguments[1])
        self.first_use(name, "\\" + name, start)
        self.hand_over(name, start, arguments[1])
        body = self.filled(d.body, arguments[0])
        if body[:1] in ("^", "_") and (self.tail + self.text[self.at : start]).rstrip()[-1:] in ("^", "_"):  # K^\inv
            body = "{" + body + "}"
        return self.put(start, arguments[1], body)

    def expand_after(self, start: int, end: int) -> int:
        r"""``\expandafter\a\b``: ``\b`` is expanded once, then ``\a`` is read. A ``\b`` whose text is not certain becomes a private character until it is read
        itself, so that no test before that takes its name for its text. Before an ``\else`` or ``\fi`` of a condition nobody can decide the command does nothing."""
        held: list[str] = []
        name, follows, at = "expandafter", None, end
        while name == "expandafter" and (first := self.compared(_AFTER_WORD.match(self.text, end).end())) is not None:  # type: ignore[union-attr]
            held.append(first[0])
            at, follows = first[1], _TOKEN.match(self.text, first[1])
            name, end = (follows[1], follows.end()) if follows else ("", at)
        self.drop(start, at)
        if follows and name in ("else", "or", "fi"):
            known = not self.conditions or self.conditions[-1].known
        else:
            known = self.certain(name) is not None if name not in self.words.ends else self.decide(name, end)[0] is not None
        if follows and known:
            self.write(self.token(follows))
        elif name and name not in ("else", "or", "fi", "begin", "end", "par"):
            waiting = Source("\\" + name, [self.place(at)], self.source.store)
            self.put(at, _AFTER_WORD.match(self.text, end).end(), self.source.store.put("waits", waiting))  # type: ignore[union-attr]
        return self.put(self.at, self.at, _joined(held)) if held else self.at

    def waits(self, text: str) -> bool:
        """Whether a command in ``text`` waits for an ``\\expandafter`` that could not be carried out."""
        return any(self.source.store.item(char[0]).kind == "waits" for char in PRIVATE.finditer(text) if char[0] < _STOP)

    def certain(self, name: str | None) -> Definition | None:
        r"""The macro ``name`` when nothing but its text can stand for it: not a robust one, one with an optional argument, or one that something may have changed."""
        d = self.known.get(("macro", name)) if name else None
        return d if isinstance(d, Definition) and d.command.endswith("command") and d.default is None and not self.known.get(("unsure", d.name)) else None

    def form(self, d: Definition, start: int) -> str:
        r"""What ``\thetable`` is defined as, for the passes: its macros expanded and its conditions decided. LaTeX decides them where it prints the
        number, so a switch is known here only when all commands of the text set it in one way."""
        if self.within == _DEEPEST:
            return d.body
        body = Source(d.body, [self.place(start)] * (d.body.count("\n") + 1), self.source.store)
        inner = _Expansion(body, self.defined, lambda token, _, code: self.report(token, start, code), self.main, self.words, trial=self.trial, is_main=self.is_main)
        inner.known = {key: _known(self.source.text, key, value) if key[0] in ("switch", "toggle") else value for key, value in self.known.items()}
        inner.within, inner.budget = self.within + 1, self.budget
        text = inner.run().text
        self.found, self.budget = self.found or inner.found, inner.budget
        return text

    def braced(self, end: int, name: str) -> int:
        r"""``\hat\vx``, ``\textbf\ours``: the macro is the whole argument, not the first token of its body."""
        i = read_arguments(self.text, end, "*o")[1]  # type: ignore[index]
        found = _taken(self.text, i, TAKES[name])
        if found is None or not any(isinstance(d := self.known.get(("macro", arg[1:])), Definition) and not d.args for arg in found[0]):
            return end
        whole = "".join("{" + arg + "}" for arg in found[0])
        return end if self.text[i : found[1]] == whole else self.put(i, found[1], whole)

    def with_braces(self, end: int, shape: str) -> int:
        r"""Gives the arguments at ``end`` the braces that some of them lack (``\multicolumn2l{x}``, ``\multirow{2}*x``): no later pass takes a single token."""
        i, given = end, ""
        for n, kind in enumerate(shape, 1):
            if kind == "o":
                (option,), i = read_arguments(self.text, i, "o")  # type: ignore[misc]
                given += "" if option is None else "[" + option.text + "]"
            elif n == len(shape) and read_arguments(self.text, i, "m") is not None:
                break  # what is in the cell is read where it stands
            elif (taken := _taken(self.text, i, 1)) is None:
                return end
            else:
                given, i = given + "{" + taken[0][0] + "}", taken[1]
        return end if self.text[end:i] == given else self.put(end, i, given)

    def before(self, start: int) -> str:
        """The last characters before ``start``."""
        return (self.tail + self.text[max(self.at, start - 200) : start])[-200:] if start >= self.at else self.tail[: start - self.at]

    def taker(self, before: str) -> str:
        """The command at the end of ``before``, but for its star, its options and a name in braces, when it is not known here: what follows may be its argument."""
        before = before.rstrip()
        while (last := before[-1:]) and last in "]}*":
            at = len(before) - 1 if last == "*" else before.rfind("[" if last == "]" else "{")
            if at < 0 or (last == "}" and re.fullmatch(r"\{\s*\\[A-Za-z@]+\s*\}", before[at:]) is None):
                return ""
            before = before[:at].rstrip()
        before, command, word = before.rpartition("\\")
        if not command or not word.isalpha() or (len(before) - len(before.rstrip("\\"))) % 2:  # text, also behind \\
            return ""
        known = word in self.defined or word in TAKES or word in _GROUPS or word in _TAKE_NONE or word in self.by_command or before.rstrip().endswith(("\\newlength", "\\newsavebox"))
        return word if not known or word in _NO_GROUPS else ""

    def is_argument(self, start: int) -> bool:
        """Whether what begins at ``start``, a group or a ``[..]``, is an argument of a command that is not known here."""
        last = len(self.text) - self.argument
        return (self.argument >= 0 and 0 <= last <= start and not self.text[last:start].strip()) or self.taker(self.before(start)) != ""

    def unit(self, start: int, end: int, name: str) -> int:
        found = read_arguments(self.text, end, UNIT_COMMANDS[name])
        if found is None:
            return end
        unit: Argument = found[0][-1]  # type: ignore[assignment]
        text = written_unit(self.plain(unit.text, UNIT_NAMES), lambda token: self.report(token, start, "unit_unknown"))
        if name == "unit" and (number := found[0][0]) is not None and "=" not in number.text:  # that of the package units
            return self.put(start, found[1], "\\SI{" + number.text + "}{" + text + "}")
        return self.put(end, found[1], self.text[end : unit.start] + "{" + text + "}")

    def arguments(self, d: Definition, i: int) -> tuple[list[str], int] | None:
        """The arguments at ``i`` and their end; TeX skips the space after the name of a macro."""
        out: list[str] = []
        if d.command not in _ENVIRONMENTS:
            i = _AFTER_WORD.match(self.text, i).end()  # type: ignore[union-attr]
        if d.command == "DeclarePairedDelimiter":  # the size of the delimiters
            i = read_arguments(self.text, i, "*o")[1]  # type: ignore[index]
        if d.args and d.default is not None:
            at = skip_space(self.text, i)
            at = skip_space(self.text, at + 1) if self.text.startswith(_STOP, at) else at
            given = None if self.text.count("\n", i, at) > 1 else read_group(self.text, at, "[")
            out.append(d.default if given is None else given[0])
            i = i if given is None else given[1]
        found = _taken(self.text, i, d.args - len(out))
        return None if found is None else (out + found[0], found[1])

    def filled(self, body: str, args: list[str]) -> str:
        body = re.sub(rf"(?<={_WIDE})\n[ \t]*(?={_WIDE})", "", self.source.store.opened(body))
        body = re.sub(r"\n[ \t]*", " ", re.sub(r"\n[ \t]*\n\s*", r"\\par ", body))
        pieces = re.split(r"((?<!\\)(?:\\\\)*(?:##|#[1-9]))", body)  # not \#1, but \\#1
        for n in range(1, len(pieces), 2):
            before, number = pieces[n][:-2], pieces[n][-1]
            pieces[n] = before + ("#" if number == "#" else args[int(number) - 1] if int(number) <= len(args) else "")
        return _joined(pieces, _STOP)  # \ifx\empty#1\empty sees a space, too

    def environment(self, start: int, end: int, word: str) -> int:
        group = read_group(self.text, skip_space(self.text, end))
        if group is None:
            return end
        name, end = group[0].strip(), group[1]
        if name == "document":
            if word == "begin" and self.is_main and not self.begun_document:
                self.begun_document = True
                return self.put(end, end, "\\relax " + "\\relax ".join(itertools.chain(*self.hooks.values())))
            missing = self.ended(self.groups[::-1], start) if word == "end" else None
            return end if missing is None else missing
        if word == "end":
            own = next((g for g in reversed(self.groups) if g.kind == name), None)
            if own is None:  # only the other branch began it
                return self.lone(start, end)
            if own.end_body is None:
                if (missing := self.missing(name, start)) is not None:
                    return missing
                self.leave(name)
                if own.command is not None:
                    mark = self.source.store.mark("list of", own.around) if name == "enumerate" else ""
                    self.out[own.command] = self.out[own.command].removesuffix("\\" + name) + mark + "\\begin{" + name + "}"
                return end
            own.kind = "env end"  # the group ends behind the end part
            return self.put(start, end, self.filled(own.end_body, []) + _LEAVE)
        return self.begin(name, start, end)

    def begin(self, name: str, start: int, end: int, command: int | None = None) -> int:
        d = self.known.get(("env", name))
        if isinstance(d, Definition):
            arguments = self.arguments(d, end)
            again = re.search(r"\\begin\s*\{" + re.escape(name) + r"\}", d.body) is not None
            if arguments is not None and not again and not d.foreign and len(self.open) < _MAX_NESTING and self.budget > 0:
                self.first_use(name, name, start)
                self.groups.append(_Group(name, self.place(start), d.end_body, command))
                return self.put(start, arguments[1], self.source.store.mark("group", "begin") + self.filled(d.body, arguments[0]))
            self.report(name, start)
            self.unread(d, start)
            for word in _branches(d.body, self.words.ends | CHOICES.keys()):  # its text shows, whatever they say
                if word[1] not in ("else", "or", "fi"):
                    self.report(word[0], start, "condition_undecided")
        elif self.known.get(("unsure", name)):
            self.report(name, start)
        return self.begun(name, end, _Group(name, self.place(start)))

    def begun(self, name: str, end: int, group: _Group) -> int:
        self.groups.append(group)
        if name in _TABLES:
            spec = read_arguments(self.text, end, "mom" if name in ("tabular*", "tabularx") else "om")
            self.groups.append(_Group("cell"))
            if spec is not None:
                return self.table_format(spec[0][-1], [group])  # type: ignore[arg-type]
        elif name.removesuffix("*") not in _NO_ARGUMENTS:  # what its arguments set may hold in it
            after = end
            while (argument := read_group(self.text, skip_space(self.text, after))) is not None:
                after = argument[1]
            group.format = len(self.text) - after if after > end else -1
        return end

    def missing(self, kind: str, start: int) -> int | None:
        r"""Put the ``\end{..}`` that are missing in the innermost group of ``kind`` before its end at ``start``."""
        inside = list(itertools.takewhile(lambda group: group.kind != kind, reversed(self.groups)))
        return None if len(inside) == len(self.groups) else self.ended(inside, start)

    def ended(self, groups: list[_Group], start: int) -> int | None:
        """End ``groups`` before ``start``, and report them: LaTeX prints such a paper, pandoc refuses it."""
        groups = [group for group in groups if group.kind not in ("cell", "env end") and group.command is None]
        for group in groups[::-1]:
            self._report("{" if group.kind == "{" else "\\begin{" + group.kind + "}", group.place, "group_not_closed")
        return self.put(start, start, "".join("}" if g.kind == "{" else "\\end{" + g.kind + "}" for g in groups)) if groups else None

    # ---- column types and pictures

    def column_type(self, start: int, end: int) -> int:
        found = read_arguments(self.text, end, "mom")
        if found is None or len(found[0][0].text.strip()) != 1:  # type: ignore[union-attr]
            return end
        letter, count, spec = found[0]
        args = int(count.text) if count is not None and count.text.strip().isdecimal() else 0
        self.set("type", letter.text.strip(), (args, spec.text))  # type: ignore[union-attr]
        return self.drop(start, found[1])

    def table_format(self, spec: Argument, holds_in: list[_Group]) -> int:
        """Reading goes on in the column format ``spec``; what is set in it holds in the cells of ``holds_in``."""
        at = self.column_spec(spec)
        for group in holds_in:
            group.format = len(self.text) - (read_group(self.text, at) or ("", at))[1]
        return at

    def column_spec(self, spec: Argument) -> int:
        """Put the own column types into the specification ``spec``; reading goes on in it, for its texts have macros too."""
        text, i, left = self.plain(spec.text), 0, 200
        while i < len(text):
            own = self.known.get(("type", text[i]))
            if own is not None and left > 0 and len(text) < 20_000:
                args, body = own  # type: ignore[misc]
                given, after = _taken(text, i + 1, args) or ([], i + 1)
                text, left = text[:i] + self.filled(body, given) + text[after:], left - 1
            elif text[i] in _COLUMN_TAKES and (taken := _taken(text, i + 1, _COLUMN_TAKES[text[i]])) is not None:
                words = "".join("{" + arg + "}" for arg in taken[0])
                text = text[: i + 1] + words + text[taken[1] :]
                i += 1 + len(words) - (len(taken[0][-1]) + 1 if text[i] == "*" else 0)  # what is repeated is a specification again
            elif text[i] in "{[":  # the options of S
                group = read_group(text, i, text[i])
                i = len(text) if group is None else group[1]
            else:
                i = word.end() if (word := _WORD.match(text, i)) else i + 1
        return spec.start if text == spec.text else self.put(spec.start, spec.end, "{" + text + "}")

    def picture_options(self, end: int) -> int:
        r"""``width=\plotwidth``: pandoc reads no macro there."""
        for option in (read_arguments(self.text, end, "*oo") or ([], end))[0][1:]:
            if option is not None and (text := self.plain(option.text)) != option.text:
                return self.put(option.start, option.end, "[" + text + "]") + len(text) + 2
        return end

    def plain(self, text: str, units: frozenset[str] = frozenset(), *, compared: bool = False) -> str:
        """``text`` with its macros without arguments. ``units``: names that mean something else there, unless the paper declares them;
        ``compared``: for a test, only those that are ``certain``."""
        for _ in range(3):
            pieces, last = [], 0
            for word in _TOKEN.finditer(text):
                d = self.certain(word[1]) if compared else self.known.get(("macro", word[1]))
                if not isinstance(d, Definition) or d.args or d.foreign:
                    continue
                if word[1] not in units or d.command == "DeclareSIUnit":
                    pieces += [text[last : word.start()], d.body]
                    last = _AFTER_WORD.match(text, word.end()).end()  # type: ignore[union-attr]
            text = _joined([*pieces, text[last:]])
        return text

    # ---- conditions

    @property
    def decided(self) -> bool:
        """Whether LaTeX is certain to carry out what stands here."""
        return all(c.known for c in self.conditions)

    def switch(self, name: str) -> str | None:
        r"""The condition that ``name`` sets: ``\ifanon`` for ``\anontrue`` and ``\anonfalse``."""
        if not name.endswith(("true", "false")):
            return None
        switch = "if" + name[: -4 if name.endswith("true") else -5]
        return switch if ("switch", switch) in self.known else None

    def said(self, word: str) -> tuple[bool | None]:
        """What a switch is set to by ``word`` (``anontrue``, ``false``); unknown in a condition nobody can decide."""
        return (word.endswith("true") if word.isalpha() and word.endswith(("true", "false")) and self.decided else None,)

    def lasting(self, key: tuple[str, str], value: tuple[bool | None] = (False,)) -> tuple[bool | None]:
        """``value`` that a section gives a switch, unless the main file gives it another one between two sections or in a macro."""
        self.switches.add(name := _named(key))
        said = self.main.later[key] if key in self.main.later else _said(self.main.written, name)
        return value if said <= {str(value[0]).lower()} and name not in self.handed else (None,)

    def astray(self, start: int) -> int | None:
        """Where Orange does not follow how long a setting at ``start`` holds, in a formula, the ``[..]`` of a command, the format of a table or an argument
        of an environment: the level of the group in which it is open from there on. ``None``: it holds until its own group ends."""
        level = next((n for n, group in enumerate(self.groups) if group.format >= 0), None)
        if level is not None:  # until the table or the environment ends
            return level
        pieces, size = [self.text[self.at : start]], 0
        for piece in reversed(self.out):
            if size > 5000 or _BLANK_LINE.search(pieces[-1]):
                break
            pieces.append(piece)
            size += len(piece)
        return len(self.groups) - 1 if is_inside(_BLANK_LINE.split("".join(pieces[::-1]))[-1]) else None

    def turn(self, key: tuple[str, str], value: tuple[bool | None], start: int) -> None:
        """A switch gets ``value``."""
        level = self.astray(start)
        if self.inputs:
            self.later.setdefault(key, set()).add(str(value[0]).lower())
        self.set(*key, self.lasting(key, value) if level is None else (None,), level)

    def declare(self, key: tuple[str, str], value: tuple[bool | None] = (False,)) -> None:
        """A switch is there from here on, with ``value`` unless LaTeX may pass over this place."""
        self.set(*key, self.lasting(key, value) if self.decided else (None,))
        if not self.decided and key[0] == "switch":
            self.doubt(key[1])

    def set_switch(self, start: int, name: str, switch: str, value: str = "") -> bool:
        """Carry out ``\\setbool{switch}{value}`` and its kin; whether it could be read."""
        switch, value = self.name(switch), self.name(value).lower()
        key = ("toggle", switch) if "toggle" in name else ("switch", "if" + switch)
        if not name.startswith(("new", "provide")):
            for one in [one for one in self.known if one[0] == key[0]] if "\\" in switch else [key]:  # it may be any of them
                self.turn(one, self.said(value or name) if one == key else (None,), start)
        elif name.startswith("new") or key not in self.known:  # \providebool: who knows whether it is there already
            self.declare(key, (False if name.startswith("new") else None,))
        return "\\" not in switch and (not value or value in ("true", "false"))

    def name(self, text: str) -> str:
        r"""``text`` as the name of a switch or its value; there is a ``\`` in it when a command in it is not known."""
        return self.source.store.written(self.plain(text, compared=True).replace(_STOP, "")).strip()

    def condition(self, start: int, end: int, name: str, *, unless: bool = False) -> int:
        if name == "newif":
            word = re.compile(r"\s*(?:\\(if[A-Za-z]+)|\{\s*\\(if[A-Za-z]+)\s*\})").match(self.text, end)
            if word is None:
                return end
            self.declare(("switch", word[1] or word[2]))
            return self.drop(start, word.end())
        if name in ("else", "or", "fi"):
            now = self.conditions[-1] if self.conditions else None
            if now is None or (name == "else" and now.divided):  # that of a condition only the template knows
                self.found = next((word for word in reversed(self.met) if not word[1]), self.met[-1] if self.met else None)
                return end
            if name == "or" and now.known:
                return end
            now.divided |= name == "else"
            if name == "fi" or now.known:
                self.conditions.pop()
            if not now.known:
                for group in self.groups[now.depth :]:  # LaTeX may not have begun it
                    group.unsure = True
                other = None if name == "fi" else self.branch_end(end, stop_at_else=True)
                begins = other is not None and re.search(r"\\begin\s*\{", self.plain(self.text[end : other[1]])) is not None
                end = self.marked("fi" if name == "fi" else "else", start, _AFTER_WORD.match(self.text, end).end())  # type: ignore[union-attr]
                missing = self.ended(self.groups[now.depth :][::-1], end) if begins else None  # each branch begins it, and LaTeX takes one: that of the last goes on
                return end if missing is None else missing
            if name == "fi":
                return self.drop_word(start, end)
            other = self.branch_end(end, stop_at_else=False, skipped=True)
            if other is None:
                self.report(now.token, start, "condition_undecided")
                return end
            return self.skip(start, end, other)
        if name not in self.words.ends:
            switch = self.switch(name) or name
            if self.named == len(self.text) - start or self.taker(self.before(start).rstrip("=\n\t ")):  # \let\blind=\anontrue: kept for later, or carried out?
                self.handed.add(_named(("switch", switch)))
            self.turn(("switch", switch), self.said(name), start)
            return self.drop_word(start, end)
        value, end = self.decide(name, end)
        value = value if value is None else value != unless
        other = self.branch_end(end, stop_at_else=True, skipped=value is False)
        if value is None or other is None:
            self.open_condition(name, start)
            return self.marked("if", start, end)
        if value or other[0] == "else":
            self.conditions.append(_Condition(True, "\\" + name, divided=not value))
        return self.drop(start, end) if value else self.skip(start, end, other)

    def skip(self, start: int, branch: int, other: tuple[str, int, int]) -> int:
        """Drop the test at ``start`` with the branch at ``branch`` and the word ``other`` that ends it."""
        for word in _branches(self.text, self.words.others, branch, other[1]) if self.words.others else ():
            if word[1] not in self.words.others:
                continue
            texts = self.branched(word[1], word.end()) > 0
            if self.trial and word[1] not in self.words.ends:
                self.met.append((word[1], texts))
            elif word[1] in self.words.ends or not texts:  # is the \else or the \fi that ended the branch its own?
                self.report(word[0], word.start(), "condition_undecided")
        return self.drop_word(start, other[2])

    def part(self, part: str, start: int, end: int) -> str:
        r"""``text[start:end]``, a ``part`` of a condition nobody can decide ("if", "else", "fi"), as a private character: pandoc has rules of its own
        for ``\iftoggle``, and takes ``{\bf a}`` in ``\ifpdf{\bf a}\fi`` for an argument."""
        written = self.text[start:end].replace(_STOP, "")
        return self.source.store.put("condition", Source(written, [self.place(start)] * (written.count("\n") + 1), self.source.store), part)

    def marked(self, part: str, start: int, end: int) -> int:
        return self.put(start, end, self.part(part, start, end)) + 1

    def open_condition(self, name: str, start: int) -> None:
        self.report("\\" + name, start, "condition_undecided")
        self.conditions.append(_Condition(False, "\\" + name, len(self.groups)))

    def decide(self, name: str, end: int) -> tuple[bool | None, int]:
        """Whether the condition ``name`` holds (``None``: unknown) and where the text behind its test begins."""
        end = _AFTER_WORD.match(self.text, end).end()  # type: ignore[union-attr]
        if name in ("iftrue", "iffalse"):
            return name == "iftrue", end
        if ("switch", name) in self.known:
            return self.known[("switch", name)][0], end  # type: ignore[index]
        if name in ("ifdefined", "ifx") and (one := self.compared(end)) is not None:
            if name == "ifdefined":
                return (self.is_defined(name, one[0][1:], end), one[1]) if _WORD.match(one[0]) else (None, end)
            if (two := self.compared(one[1])) is not None:
                return self.alike(one[0], two[0], end), two[1]
        if name == "if" and (one := self.character(end)) and (two := self.character(one[1])) and (one[0] or two[0].isdigit()):  # \if0\blind{..}: no argument of \blind
            return one[0] == two[0] if one[0] and two[0] else None, two[1]
        test = _NUMBER_TESTS[name].match(self.text, end) if name in _NUMBER_TESTS else None
        if test is None or _NUMBER_TESTS[name].fullmatch(self.plain(test[0])) is None:  # a macro may hold more than the number
            return None, end
        return None, _AFTER_WORD.match(self.text, test.end()).end()  # type: ignore[union-attr]

    def is_condition(self, name: str) -> bool:
        """Whether ``name`` is one here: a switch is none before its ``\\newif``."""
        return name in _CONDITIONS or ("switch", name) in self.known

    def compared(self, at: int) -> tuple[str, int] | None:
        """The token at ``at``, and where the next one starts."""
        token = _COMPARED.match(self.text, at)
        if token is None:
            return None
        return token[1], _AFTER_WORD.match(self.text, token.end()).end() if _WORD.match(token[1]) else token.end()  # type: ignore[union-attr]

    def character(self, at: int) -> tuple[str, int] | None:
        r"""The character that ``\if`` compares at ``at``, "" for a command that may be one, and where the next token starts; ``None``: who knows what it compares."""
        token = self.compared(at)
        if token is None or token[0] in ("#", "~", "}", "@") or PRIVATE.match(token[0]):  # @: \if@twocolumn
            return None
        if token[0][0] != "\\":
            return token[0][0] if token[0].strip() else " ", token[1]
        name = self.taker(token[0])
        if not name or name[:2] == "if" or name in DEFINERS or name in ("else", "or", "fi"):
            return None
        sure, text = self.plain(token[0], compared=True), self.plain(token[0])
        if _ONE_CHARACTER.fullmatch(sure):
            return sure, token[1]
        return ("", token[1]) if _ONE_CHARACTER.fullmatch(text) or ("macro", name) not in self.known else None

    def alike(self, one: str, two: str, at: int) -> bool | None:
        r"""Whether ``\ifx`` takes the two tokens for the same; ``None``: nobody knows."""
        one, two = (" " if token.isspace() else token for token in (one, two))
        if one == two:
            return True
        if self.waits(one + two):
            return None
        if "\\undefined" in (one, two):
            other = one if two == "\\undefined" else two
            known = self.is_defined("ifx", other[1:], at) if _WORD.match(other) else True
            return None if known is None else not known
        if "\\\\" in (one, two):  # it is like nothing else, but for this name of it in a table
            return None if "\\tabularnewline" in (one, two) else False
        meanings = [self.meaning(one), self.meaning(two)]
        if None in meanings:
            return None
        commands = [m for m in meanings if isinstance(m, str) and _WORD.match(m)]
        if len(commands) == 2 and "\\relax" not in commands:  # \le is \leq: nobody knows it of two commands
            return None
        return meanings[0] == meanings[1]

    def is_defined(self, condition: str, name: str, at: int) -> bool | None:
        """Whether ``name`` is defined here. What only the template and its packages can tell is assumed, and reported."""
        switch = name if ("switch", name) in self.known else self.switch(name)
        if self.may_lack(name) or self.may_lack(switch) or (switch in self.main.maybe and ("switch", switch) in self.main.known):
            return None
        if name in _LATEX or switch is not None or ("macro", name) in self.known or ("env", name) in self.known:
            return True
        if name in self.words.free:
            return False
        if name in self.main.macros:
            return True
        if name in self.main.maybe or self.is_main:  # in the main file nobody would see the entry
            return None
        self.report("\\" + condition + "\\" + name, at, "condition_undecided")
        return name in self.defined

    def meaning(self, token: str) -> object:
        r"""What ``\ifx`` compares: a character, a command that stands for itself, or a definition. ``None``: nobody knows."""
        name = token[1:] if _WORD.match(token) else ""
        if self.known.get(("unsure", name)) or name in _CHARACTERS:
            return None
        if (d := self.certain(name)) is not None:
            return d.args, d.star if d.args else "", self.tokens(d.body)
        if ("macro", name) in self.known:  # a robust command, or one with an optional argument, is a command of its own whatever it prints
            return (token,)
        return token if not name or name in self.defined or name in self.by_command else None

    def tokens(self, text: str) -> str:
        r"""``text`` as TeX compares it: a blank line is ``\par``, several spaces are one, and none is behind a command, whose end is ``\0``: ``\a b`` is not ``\ab``."""
        text = re.sub(r"\n[ \t]*\n\s*", r" \\par ", self.source.store.written(text.replace(_STOP, "\0")))
        return re.sub(r"(\\[A-Za-z]+) ?\0?|(\\ ) ?|\\.", lambda m: m[1] + "\0" if m[1] else m[2] or m[0], re.sub(r"\s+", " ", text))

    def branched(self, name: str, i: int) -> int:
        r"""How many arguments the condition ``name`` takes, its two branches with them; 0: none. One of a package that does not end with ``\fi`` takes
        all the groups that follow it, when there are two or more."""
        if name in CHOICES:
            return CHOICES[name] + 2
        count = 0
        while name in self.words.others and (group := read_group(self.text, skip_space(self.text, i))) is not None:
            count, i = count + 1, group[1]
        return count if count > 1 else 0

    def choose(self, name: str, tested: list[str], at: int) -> bool | None:
        """Whether the condition ``name`` at ``at`` holds, whose branches are arguments; ``None``: unknown."""
        if self.text.startswith(("*", "["), skip_space(self.text, at + len(name) + 1)) or any(map(self.waits, tested)):  # \IfStrEq*, \IfSubStr[2]
            return None
        first, wanted, compared = tested[0].strip() if tested else "", True, name == "IfStrEq"
        if name == "ifthenelse":  # of its tests only \equal{..}{..} and \boolean{..}
            test = _TEST.match(tested[0])
            found = read_arguments(tested[0], test.end(), "mm" if test[2] == "equal" else "m") if test else None
            if test is None or found is None or tested[0][found[1] :].strip():
                return None
            name, wanted, tested, compared = test[2], test[1] is None, [x.text for x in found[0]], True  # type: ignore[union-attr]
            first = tested[0].strip()
        if name in ("boolean", "ifbool", "notbool", "iftoggle", "nottoggle"):
            switch = self.name(first)
            value = None if "\\" in switch else self.known.get(("toggle", switch) if "toggle" in name else ("switch", "if" + switch), (None,))[0]  # type: ignore[index]
            return None if value is None else value is (wanted and name[:3] != "not")
        if name in ("ifdef", "ifundef") and _WORD.fullmatch(first):
            return None if (known := self.is_defined(name, first[1:], at)) is None else known is (name == "ifdef")
        if name == "ifdefempty":
            return None if (meaning := self.meaning(first)) is None else meaning == self.meaning("\\empty")
        if name in ("ifblank", "notblank", "IfBlankTF"):
            return (not first) is (name != "notblank")
        if name not in ("equal", "ifstrempty", "ifstrequal", "IfStrEq"):
            return None
        one, two = tested if len(tested) == 2 else (tested[0], "")
        one, two = (self.tokens(self.plain(text, compared=True) if compared else text) for text in (one, two))
        if compared and one != two and "\\" in one + two:  # what a command prints is not known; is it nothing?
            rest = one or two
            unknown = any(("macro", word) in self.known or word not in self.defined for word in _WORD.findall(rest))
            while (less := re.sub(r"\\[A-Za-z]+\0|\{[^{}]*\}", "", rest)) != rest:
                rest = less
            if (one and two) or (unknown and not rest.strip()) or "\\fi\0" in one + two:
                return None
        return (one == two) is wanted

    def branch_end(self, i: int, *, stop_at_else: bool, skipped: bool = False) -> tuple[str, int, int] | None:
        r"""``(word, start, end)`` of the ``\fi`` (or ``\else``) of the condition whose branch starts at ``i``; ``skipped``: TeX passes over it, when it reads this at all."""
        depth = 0
        for word in _branches(self.text, self.words.ends, i, skipped=self.is_condition if skipped and self.decided else None):
            if word[1] not in ("else", "or", "fi"):
                depth += 1
            elif word[1] == "fi" and depth:
                depth -= 1
            elif word[1] == "fi" or (stop_at_else and not depth):
                return word[1], word.start(), word.end()
        return None
