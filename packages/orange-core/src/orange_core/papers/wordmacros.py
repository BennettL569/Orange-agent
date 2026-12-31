r"""The macros of a paper, expanded the way TeX does it: one pass from left to right.

No macro is left to pandoc: a macro can hide a table, a label, a condition or a formula that the passes have
to see, and which one does cannot be told from its body alone. The pass reads the text like TeX: the
replacement of a macro is put in front of the rest and read again, definitions hold until their group
ends, a condition that is known drops the branch not taken. Scopes, definitions inside arguments and
bodies, and macros that open or close environments then work without rules of their own. Only what sets the
form of a number (``\\thetable``) stays in the text, as one private character (``Store``), for the passes; two others
stand where the group of an environment of the author's own begins and ends, for nothing else shows it any more.

Not TeX, on purpose: what cannot be expanded (missing arguments, endless macros, conditions on numbers) is
reported and left visible. ``\def``, ``\let``, ``\global`` and names with ``@`` are not known here: the
source check refuses them in the text of a paper.
"""

from __future__ import annotations

import itertools
import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field

from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordscan import (
    PRIVATE,
    Argument,
    Origin,
    Source,
    Store,
    between,
    grows,
    read_arguments,
)
from orange_core.papers.wordunits import UNIT_COMMANDS, UNIT_NAMES, written_unit

__all__ = ["CHOICES", "CONDITIONS", "DEFINERS", "Definition", "Main", "definition_at", "definitions", "expand", "read_main"]

_XPARSE_ENVIRONMENTS = frozenset({"NewDocumentEnvironment", "RenewDocumentEnvironment", "ProvideDocumentEnvironment", "DeclareDocumentEnvironment"})
_ENVIRONMENTS = _XPARSE_ENVIRONMENTS | {"newenvironment", "renewenvironment"}
_XPARSE = _XPARSE_ENVIRONMENTS | {"NewDocumentCommand", "RenewDocumentCommand", "ProvideDocumentCommand", "DeclareDocumentCommand"}
DEFINERS = _ENVIRONMENTS | _XPARSE | {
    "newcommand", "renewcommand", "providecommand", "DeclareRobustCommand", "DeclareMathOperator", "DeclarePairedDelimiter", "DeclareSIUnit",
}  # fmt: skip
# how LaTeX prints a counter: redefined it is no macro of the text, the passes read it
_NUMBER_FORMS = re.compile(r"the[A-Za-z]+|labelenumi{1,3}v?")
_COMMON = frozenset(
    "textbf textit emph texttt textrm textsc textsuperscript footnote title author maketitle documentclass par cite citep citet url href ensuremath "
    "mathbb mathbf mathcal mathrm bm boldsymbol frac sqrt sum".split()
)
CONDITIONS = frozenset(
    "if ifcat ifnum ifdim ifodd ifvmode ifhmode ifmmode ifinner ifvoid ifhbox ifvbox ifx ifeof iftrue iffalse ifcase ifdefined "
    "ifcsname iffontchar".split()
)
# conditions whose branches are arguments, the last two -> how many stand before those
CHOICES = dict.fromkeys(
    "ifthenelse ifblank notblank ifstrempty IfBlankTF IfNoValueTF IfValueTF IfBooleanTF ifbool notbool iftoggle nottoggle ifboolexpr ifdef ifundef ifcsdef "
    "ifcsundef ifdefmacro ifcsmacro ifdefparam ifcsparam ifdefprefix ifcsprefix ifdefprotected ifcsprotected ifdefltxprotect ifcsltxprotect ifdefempty "
    "ifcsempty ifdefvoid ifcsvoid ifnumodd ifrmnum iflanguage IfInteger IfDecimal".split(), 1
) | dict.fromkeys(
    "ifstrequal IfStrEq IfSubStr IfBeginWith IfEndWith IfEq ifdefstring ifcsstring ifdefequal ifcsequal ifdefstrequal ifcsstrequal ifnumequal ifnumgreater "
    "ifnumless ifdimequal ifdimgreater ifdimless ifinlist ifinlistcs xifinlist xifinlistcs".split(), 2
) | {"ifnumcomp": 3, "ifdimcomp": 3}  # fmt: skip
_TEST = re.compile(r"\s*(\\(?:not|NOT)(?![A-Za-z])\s*)?\\(equal|boolean)(?![A-Za-z])")
# \newboolean{x} and \newbool{x} are \newif\ifx, and a toggle is a switch of the same kind -> how many arguments they take
_SWITCHING = dict.fromkeys(
    "newboolean provideboolean newbool providebool booltrue boolfalse newtoggle providetoggle toggletrue togglefalse".split(), 1
) | {"setboolean": 2, "setbool": 2, "settoggle": 2}  # fmt: skip
_ENGINES = frozenset("ifpdf ifpdftex ifxetex ifluatex ifvtex ifPDFTeX ifXeTeX ifLuaTeX ifLuaHBTeX ifTUTeX iftwocolumn".split())  # \ifpdf{\bf a}{\it b}\fi: they end with \fi
_NUMBER = r"\s*(?:[+-]\s*)?(?:\\count\s*\d+|\\value\s*\{[^{}]*\}|\\[A-Za-z]+|\d+)"
_LENGTH = r"\s*(?:[+-]\s*)?(?:\\(?:wd|ht|dp|dimen)\s*(?:\d+|\\[A-Za-z]+)|[\d.]*\\[A-Za-z]+|[\d.]+\s*(?:pt|cm|mm|in|bp|pc|em|ex|sp))"
_NUMBER_TESTS = {name: re.compile(test) for name, test in {"ifnum": _NUMBER + r"\s*[<=>]" + _NUMBER, "ifdim": _LENGTH + r"\s*[<=>]" + _LENGTH, "ifodd": _NUMBER, "ifcase": _NUMBER}.items()}
_HOOKS = ("AtEndPreamble", "AtBeginDocument")  # in the order in which LaTeX carries them out
_GROUP_WORDS = {"bgroup": "{", "begingroup": "{", "egroup": "}", "endgroup": "}"}
_NO_ENVIRONMENTS = frozenset({"head", "firsthead", "foot", "lastfoot", "group", "input", "csname", "note"})  # \endhead and the like end no environment
# how many arguments a command takes that may stand there without braces
_TAKES = dict.fromkeys(
    "hat bar tilde dot ddot vec check breve acute grave mathring widehat widetilde overline underline overrightarrow overleftarrow overbrace underbrace "
    "mathbb mathbf mathcal mathrm mathit mathsf mathtt mathfrak mathscr bm boldsymbol pmb operatorname sqrt text textbf textit emph texttt textsc "
    "textrm textsf textnormal mbox textsuperscript textsubscript".split(), 1
) | dict.fromkeys("frac dfrac tfrac cfrac nicefrac binom dbinom tbinom overset underset stackrel".split(), 2)  # fmt: skip
_TABLES = frozenset({"tabular", "tabular*", "tabularx", "longtable", "longtable*", "array"})
_LEAVE = "\U000dffff"  # stands behind the end part of an environment: its group ends there
_STOP = "\U000dfffe"  # between a control word that ends a body and a space of the text: that space prints
_TWO_TOKENS = re.compile(rf"\s*({_STOP}\s|\\[A-Za-z]+\s*|\\.|\S)({_STOP}\s|\\[A-Za-z]+|\\.|.)", re.S)
_LINE_START = re.compile(r"(?:^|\n)[ \t]*$")
_WIDE = "[\u2e80-\u9fff\uff00-\uff60—…]"
_TOKEN = re.compile(r"\\([A-Za-z]+)|\\.|[{}&]|" + _LEAVE + "|" + _STOP, re.S)
_WORD = re.compile(r"\\([A-Za-z]+)")
_SWITCH = re.compile(r"\\(if(?!f(?![A-Za-z]))[A-Za-z]+)")  # \ifshort of a class, not \iff
_AFTER_WORD = re.compile(r"[ \t]*(?:\n(?![ \t]*\n)[ \t]*)?")  # what TeX skips after a control word
_MAX_NESTING = 60
_MAX_INSERTED = 1_000_000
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
        body = read_group(text, skip_space(text, at))
        if body is None:
            return None
        bodies.append(body[0])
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


def _joined(pieces: list[str]) -> str:
    out = ""
    for piece in pieces:
        out += " " + piece if grows(out, piece) else piece
    return out


@dataclass
class _Group:
    kind: str  # "{", "cell" or the name of an environment
    place: Origin = (None, None)
    end_body: str | None = None  # of an own environment
    command: int | None = None  # begun by its command: where that stands in ``out``
    around: str = ""  # the environment such a command stands in: LaTeX goes on with a list by that name
    saved: dict[tuple[str, str], object] = field(default_factory=dict)  # what stood there before


@dataclass
class _Condition:
    known: bool
    depth: int = 0  # so many groups are around it


@dataclass
class Main:
    """What the main file leaves for the sections."""

    text: str = ""  # what LaTeX carries out before the first section, with its macros expanded and the hooks where the document begins
    known: dict[tuple[str, str], object] = field(default_factory=dict)  # its switches; (None,): nobody knows how one is set
    macros: set[str] = field(default_factory=set)  # those it defines
    maybe: set[str] = field(default_factory=set)  # those of which that is not sure


def expand(source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None], main: Main | None = None) -> Source:
    """``source`` with its macros expanded. ``handled``: the commands Orange rewrites itself, which are known to be
    defined; ``report``: called with a token that could not be read as TeX does, its place and the code of the entry;
    ``main``: the main file, whose switches hold in ``source``."""
    return _Expansion(source, handled, report, main or Main()).run()


def read_main(main: str, store: Store) -> Main:
    """The main file, without comments. A switch is known when it is set the same way at every ``\\input`` and at the end, and no command
    says something else that stands where nobody can tell whether LaTeX carries it out; a macro when it is defined at all of these places."""
    if "\\begin{document}" not in main:
        main += "\\begin{document}"
    reading = _Expansion(Source.of(PRIVATE.sub("", main), None, store), frozenset(), lambda *_: None, Main())
    reading.inputs = []
    text = reading.run().text
    places = [*reading.inputs, reading.known]
    found = Main(text if reading.front is None else reading.front, macros={name for kind, name in reading.known if kind == "macro" and all((kind, name) in known for known in places)} - reading.unsure)
    found.maybe = {d.name for d in definitions(main)} - found.macros
    for (kind, name), value in reading.known.items():
        if kind in ("switch", "toggle"):
            plain = re.escape(name.removeprefix("if") if kind == "switch" else name)
            said = re.findall(rf"\\(?:{plain}|(?:bool|toggle)(?=[a-z]+\s*\{{\s*{plain}\s*\}})|set[a-z]+\s*\{{\s*{plain}\s*\}}\s*\{{\s*)(true|false)", main, re.I)
            sure = all(known.get((kind, name)) == value for known in places) and {word.lower() == "true" for word in said} <= {value[0]}  # type: ignore[index]
            found.known[kind, name] = value if sure else (None,)
    return found


class _Expansion:
    def __init__(self, source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None], main: Main) -> None:
        self.source, self.defined = source, handled | _COMMON
        self.own = {d.name for d in definitions(source.text)}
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
        # in force: "macro", "env", "switch", "toggle", "type"
        self.known: dict[tuple[str, str], object] = dict(main.known)
        self.main = main
        self.unsure: set[str] = set()  # macros defined in a condition nobody can decide
        # of the main file while it is read: what waits for \begin{document}, what is known at each \input behind that, and the text before the first one
        self.hooks: dict[str, list[str]] = {name: [] for name in _HOOKS}
        self.inputs: list[dict[tuple[str, str], object]] | None = None
        self.front: str | None = None
        self.begun_document = False
        self.open: list[int] = []  # characters behind each replacement that is being read
        self.budget = _MAX_INSERTED
        self.endless: dict[str, bool] = {}
        self.reported: set[tuple[Origin, str, int]] = set()
        self._report = report
        # \X .. \endX is \begin{X} .. \end{X}: \newenvironment{mine}{\small\theorem}{\endtheorem}
        named = re.findall(r"\\(?:newtheorem|newenvironment)\*?\s*\{\s*([A-Za-z]+)\s*\}", source.text)
        self.by_command = set(re.findall(r"\\end([A-Za-z]+)", source.text)) - (_NO_ENVIRONMENTS - set(named))
        self.undecided = False  # there was a condition nobody can decide
        declared = re.findall(r"\\(?:newif\s*\{?\s*\\if|(?:new|provide)bool(?:ean)?\s*\{\s*)([A-Za-z]+)", source.text)
        self.switches = CONDITIONS | {"if" + name for name in declared} | {name for kind, name in self.known if kind == "switch"}
        self.foreign = {word[1] for word in _SWITCH.finditer(source.text) if not self.branched(word[1], word.end())}  # those of a class or a package
        self.foreign -= self.switches | CHOICES.keys() | self.own | main.macros
        self.switches |= self.foreign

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

    # ---- what is in force

    def set(self, kind: str, name: str, value: object) -> None:
        key = (kind, name)
        if self.groups:
            self.groups[-1].saved.setdefault(key, self.known.get(key))
        self.known[key] = value
        self.endless.clear()

    def leave(self, kind: str) -> _Group | None:
        """End the innermost group of ``kind`` and all inside it."""
        if not any(group.kind == kind for group in self.groups):
            return None
        while True:
            group = self.groups.pop()
            for key, value in group.saved.items():
                if value is None:
                    self.known.pop(key, None)
                else:
                    self.known[key] = value
                self.endless.clear()
            if group.kind == kind:
                return group

    def define(self, d: Definition) -> str:
        """``d`` holds from here on: ``"gone"``, or ``"kept"`` when a pass or the reader needs it."""
        known = ("macro", d.name) in self.known
        if d.command == "renewcommand" and not known and _NUMBER_FORMS.fullmatch(d.name):
            return "kept"
        if not known and not all(c.known for c in self.conditions):
            self.unsure.add(d.name)
        if d.command != "providecommand" or not (known or d.name in self.defined):
            self.set("env" if d.command in _ENVIRONMENTS else "macro", d.name, d)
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
        while (found := _TOKEN.search(self.text, i)) is not None:
            i = self.token(found)
        self.write(len(self.text))
        return Source("".join(self.out), self.lines, self.source.store)

    def token(self, found: re.Match[str]) -> int:
        """Deal with one token; the result is where reading goes on."""
        start, end, name = found.start(), found.end(), found[1]
        while self.open and len(self.text) - start <= self.open[-1]:
            self.open.pop()
        if name is None or name == "tabularnewline":
            if found[0] == "{":
                self.groups.append(_Group("{", self.place(start)))
            elif found[0] == "}":
                self.leave("{")
            elif found[0] == _LEAVE:
                if (missing := self.missing("env end", start)) is not None:
                    return missing
                self.leave("env end")
                return self.put(start, end, self.source.store.mark("group", "end")) + 1
            elif found[0] == _STOP:
                self.write(start)
                self.text = ("{}" if grows(self.tail, "a") else "") + self.text[end:]
                self.at = 0
                return 0
            elif found[0] in ("&", "\\\\", "\\tabularnewline") and self.groups and self.groups[-1].kind == "cell":
                self.leave("cell")
                self.groups.append(_Group("cell"))
            return end
        if name in _GROUP_WORDS:
            brace = _GROUP_WORDS[name]
            self.groups.append(_Group("{", self.place(start))) if brace == "{" else self.leave("{")
            return self.put(start, _AFTER_WORD.match(self.text, end).end(), brace) + 1  # type: ignore[union-attr]
        if name in DEFINERS and (d := definition_at(self.text, start)) is not None:
            if d.name in ("figurename", "tablename"):  # the captions have Orange's names
                self.report("\\" + name + "{\\" + d.name + "}", start, "command_skipped")
            if self.define(d) == "gone":
                return self.drop(start, d.end)
            lines = [self.place(start)] * (self.text.count("\n", start, d.end) + 1)
            text = self.text[start : d.end]
            kept = self.source.store.put("definition", Source(text if d.foreign else self.plain(text), lines, self.source.store))
            return self.put(start, d.end, kept) + 1
        if name == "newcolumntype":
            return self.column_type(start, end)
        if name == "newif" or name in self.switches or name in ("else", "or", "fi") or (name.endswith(("true", "false")) and self.switch(name)):
            return self.condition(start, end, name)
        if name in _SWITCHING and (given := self.taken(name, _SWITCHING[name], end)) is not None:
            self.set_switch(name, *given[0])
            return self.drop(start, given[1])
        if name in ("begin", "end"):
            return self.environment(start, end, name)
        if self.inputs is not None and name in ("input", "include") and self.begun_document:
            if self.front is None:
                self.front = "".join(self.out) + self.text[self.at : start]
            self.inputs.append(dict(self.known))
            return end
        if self.inputs is not None and name in _HOOKS and all(c.known for c in self.conditions) and (given := self.taken(name, 1, end)) is not None:
            if self.begun_document:  # too late to wait
                return self.put(start, given[1], given[0][0])
            self.hooks[name].append(given[0][0])
            return self.drop(start, given[1])
        if name == "multicolumn" and (arguments := read_arguments(self.text, end, "mm")) is not None:
            return self.column_spec(arguments[0][1])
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
        if d is None and (count := self.branched(name, end)) and (given := self.taken(name, count, end)) is not None:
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
            return self.unit(start, end, name) if name in UNIT_COMMANDS else self.braced(end, name) if name in _TAKES else end
        if d.foreign:
            self.report("\\" + name, start)
            return end
        arguments = self.arguments(d, end)
        if arguments is None or self.is_endless(name) or len(self.open) >= _MAX_NESTING or self.budget <= 0:
            self.report("\\" + name, start)
            shown = "\\texttt{\\textbackslash{}" + name + "}"
            return self.put(start, end, shown) + len(shown)
        body = self.filled(d.body, arguments[0])
        if body[:1] in ("^", "_") and (self.tail + self.text[self.at : start]).rstrip()[-1:] in ("^", "_"):  # K^\inv
            body = "{" + body + "}"
        return self.put(start, arguments[1], body)

    def braced(self, end: int, name: str) -> int:
        r"""``\hat\vx``, ``\textbf\ours``: the macro is the whole argument, not the first token of its body."""
        i = read_arguments(self.text, end, "*o")[1]  # type: ignore[index]
        found = self.taken(name, _TAKES[name], i)
        if found is None or not any(isinstance(d := self.known.get(("macro", arg[1:])), Definition) and not d.args for arg in found[0]):
            return end
        whole = "".join("{" + arg + "}" for arg in found[0])
        return end if self.text[i : found[1]] == whole else self.put(i, found[1], whole)

    def unit(self, start: int, end: int, name: str) -> int:
        found = read_arguments(self.text, end, UNIT_COMMANDS[name])
        if found is None:
            return end
        unit: Argument = found[0][-1]  # type: ignore[assignment]
        text = written_unit(self.plain(unit.text, UNIT_NAMES), lambda token: self.report(token, start, "unit_unknown"))
        if name == "unit" and (number := found[0][0]) is not None and "=" not in number.text:  # that of the package units
            return self.put(start, found[1], "\\SI{" + number.text + "}{" + text + "}")
        return self.put(end, found[1], self.text[end : unit.start] + "{" + text + "}")

    def taken(self, name: str, count: int, i: int) -> tuple[list[str], int] | None:
        """The ``count`` arguments at ``i`` of the command ``name``, with braces or without."""
        if name in CHOICES:
            i = read_arguments(self.text, i, "*o")[1]  # type: ignore[index]
        return self.arguments(Definition(name, name, i, i, args=count), i)

    def arguments(self, d: Definition, i: int) -> tuple[list[str], int] | None:
        """The arguments at ``i`` and their end; TeX skips the space after the name of a macro."""
        out: list[str] = []
        if d.command not in _ENVIRONMENTS:
            i = _AFTER_WORD.match(self.text, i).end()  # type: ignore[union-attr]
        if d.command == "DeclarePairedDelimiter":  # the size of the delimiters
            i = read_arguments(self.text, i, "*o")[1]  # type: ignore[index]
        if d.args and d.default is not None:
            at = skip_space(self.text, i)
            given = None if self.text.count("\n", i, at) > 1 else read_group(self.text, at, "[")
            out.append(d.default if given is None else given[0])
            i = i if given is None else given[1]
        while len(out) < d.args:
            at = skip_space(self.text, i)
            at = skip_space(self.text, at + 1) if self.text.startswith(_STOP, at) else at
            group = read_group(self.text, at)
            token = re.compile(r"(?!\\(?:begin|end|par)(?![A-Za-z]))(?:\\(?:[A-Za-z]+|.)|[^\s{}\\])").match(self.text, at)
            if self.text.count("\n", i, at) > 1 or (group is None and token is None):
                return None
            out.append(token[0] if group is None else group[0])  # type: ignore[index]
            i = token.end() if group is None else group[1]  # type: ignore[union-attr]
        return out, i

    def filled(self, body: str, args: list[str]) -> str:
        body = re.sub(rf"(?<={_WIDE})\n[ \t]*(?={_WIDE})", "", self.source.store.opened(body))
        body = re.sub(r"\n[ \t]*", " ", re.sub(r"\n[ \t]*\n\s*", r"\\par ", body))
        pieces = re.split(r"((?<!\\)(?:\\\\)*(?:##|#[1-9]))", body)  # not \#1, but \\#1
        for n in range(1, len(pieces), 2):
            before, number = pieces[n][:-2], pieces[n][-1]
            given = "#" if number == "#" else args[int(number) - 1] if int(number) <= len(args) else ""
            pieces[n] = before + (_STOP if given.isspace() and grows((pieces[n - 1] + before).rstrip(), "a") else "") + given  # \ifx\empty#1\empty sees that space
        return _joined(pieces)

    def environment(self, start: int, end: int, word: str) -> int:
        group = read_group(self.text, skip_space(self.text, end))
        if group is None:
            return end
        name, end = group[0].strip(), group[1]
        if name == "document":
            if word == "begin" and self.inputs is not None and not self.begun_document:
                self.begun_document = True
                return self.put(end, end, "\\relax " + "\\relax ".join(itertools.chain(*self.hooks.values())))
            missing = self.ended(self.groups[::-1], start) if word == "end" else None
            return end if missing is None else missing
        if word == "end":
            own = next((g for g in reversed(self.groups) if g.kind == name), None)
            if own is None or own.end_body is None:
                if (missing := self.missing(name, start)) is not None:
                    return missing
                if self.leave(name) is None and self.undecided:  # the end of what only the other branch began
                    self.report("\\end{" + name + "}", start, "command_skipped")
                    return self.drop(start, end)
                if own is not None and own.command is not None:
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
                self.groups.append(_Group(name, self.place(start), d.end_body, command))
                return self.put(start, arguments[1], self.source.store.mark("group", "begin") + self.filled(d.body, arguments[0]))
            self.report(name, start)
        return self.begun(name, end, _Group(name, self.place(start)))

    def begun(self, name: str, end: int, group: _Group) -> int:
        self.groups.append(group)
        if name in _TABLES:
            spec = read_arguments(self.text, end, "mom" if name in ("tabular*", "tabularx") else "om")
            self.groups.append(_Group("cell"))
            if spec is not None:
                return self.column_spec(spec[0][-1])  # type: ignore[arg-type]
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

    def column_spec(self, spec: Argument) -> int:
        """Put the own column types into the specification ``spec``; reading goes on in it, for its texts have macros too."""
        text, i, left = self.plain(spec.text), 0, 200
        while i < len(text):
            own = self.known.get(("type", text[i]))
            if text[i] == "*" and (count := read_group(text, skip_space(text, i + 1))) is not None:
                i = skip_space(text, count[1]) + 1  # what is repeated is a specification again
            elif text[i] == "{":
                group = read_group(text, i)
                i = len(text) if group is None else group[1]
            elif own is not None and left > 0 and len(text) < 20_000:
                args, body = own  # type: ignore[misc]
                given, after = [], i + 1
                for _ in range(args):
                    group = read_group(text, skip_space(text, after))
                    if group is not None:
                        given.append(group[0])
                        after = group[1]
                text, left = text[:i] + self.filled(body, given) + text[after:], left - 1
            else:
                i += 1
        return spec.start if text == spec.text else self.put(spec.start, spec.end, "{" + text + "}")

    def picture_options(self, end: int) -> int:
        r"""``width=\plotwidth``: pandoc reads no macro there."""
        for option in (read_arguments(self.text, end, "*oo") or ([], end))[0][1:]:
            if option is not None and (text := self.plain(option.text)) != option.text:
                return self.put(option.start, option.end, "[" + text + "]") + len(text) + 2
        return end

    def plain(self, text: str, units: frozenset[str] = frozenset(), *, compared: bool = False) -> str:
        """``text`` with its macros without arguments. ``units``: names that mean something else there, unless the paper declares them;
        ``compared``: a robust one stays, as LaTeX compares it by its name."""
        for _ in range(3):
            pieces, last = [], 0
            for word in _TOKEN.finditer(text):
                d = self.known.get(("macro", word[1]))
                if not isinstance(d, Definition) or d.args or d.foreign or (compared and not d.command.endswith("command")):
                    continue
                if word[1] not in units or d.command == "DeclareSIUnit":
                    pieces += [text[last : word.start()], d.body]
                    last = _AFTER_WORD.match(text, word.end()).end()  # type: ignore[union-attr]
            text = _joined([*pieces, text[last:]])
        return text

    # ---- conditions

    def switch(self, name: str) -> bool:
        return ("switch", "if" + name.removesuffix("true").removesuffix("false")) in self.known

    def said(self, word: str) -> tuple[bool | None]:
        """What a switch is set to by ``word`` (``anontrue``, ``false``); unknown in a condition nobody can decide."""
        return (word.endswith("true") if word.isalpha() and word.endswith(("true", "false")) and all(c.known for c in self.conditions) else None,)

    def set_switch(self, name: str, switch: str, value: str = "") -> None:
        switch, value = self.plain(switch).strip(), self.plain(value).strip().lower()
        key = ("toggle", switch) if "toggle" in name else ("switch", "if" + switch)
        if not name.startswith(("new", "provide")):
            self.set(*key, self.said(value or name))
        elif name.startswith("new") or key not in self.known:
            self.set(*key, (False,))

    def condition(self, start: int, end: int, name: str) -> int:
        if name == "newif":
            word = re.compile(r"\s*(?:\\(if[A-Za-z]+)|\{\s*\\(if[A-Za-z]+)\s*\})").match(self.text, end)
            if word is None:
                return end
            self.set("switch", word[1] or word[2], (False,))
            return self.drop(start, word.end())
        if name in ("else", "or", "fi"):
            if not self.conditions or (name == "or" and self.conditions[-1].known):
                return end
            now = self.conditions.pop() if name == "fi" else self.conditions[-1]
            if not now.known:
                other = None if name == "fi" else self.branch_end(end, stop_at_else=True)
                begins = other is not None and re.search(r"\\begin\s*\{", self.plain(self.text[end : other[1]])) is not None
                end = self.marked("fi" if name == "fi" else "else", start, end)
                missing = self.ended(self.groups[now.depth :][::-1], end) if begins else None  # each branch begins it, and LaTeX takes one: that of the last goes on
                return end if missing is None else missing
            if name == "fi":
                return self.drop_word(start, end)
            self.conditions.pop()
            other = self.branch_end(end, stop_at_else=False)
            return end if other is None else self.drop_word(start, other[2])
        if name not in self.switches:
            self.set("switch", "if" + name.removesuffix("true").removesuffix("false"), self.said(name))
            return self.drop_word(start, end)
        after = end
        value, end = self.decide(name, end)
        other = self.branch_end(end, stop_at_else=True)
        if value is None or other is None:
            if other is None and name in self.foreign:
                return after
            self.open_condition(name, start)
            return after if other is None else self.marked("if", start, end)
        if value:
            self.conditions.append(_Condition(True))
            return self.drop_word(start, end)
        if other[0] == "else":
            self.conditions.append(_Condition(True))
        return self.drop_word(start, other[2])

    def part(self, part: str, start: int, end: int) -> str:
        r"""``text[start:end]``, a ``part`` of a condition nobody can decide ("if", "else", "fi"), as a private character: pandoc has rules of its own
        for ``\iftoggle``, and takes ``{\bf a}`` in ``\ifpdf{\bf a}\fi`` for an argument."""
        written = self.text[start:end].replace(_STOP, "")
        return self.source.store.put("condition", Source(written, [self.place(start)] * (written.count("\n") + 1), self.source.store), part)

    def marked(self, part: str, start: int, end: int) -> int:
        end = _AFTER_WORD.match(self.text, end).end()  # type: ignore[union-attr]
        return self.put(start, end, self.part(part, start, end)) + 1

    def open_condition(self, name: str, start: int) -> None:
        self.report("\\" + name, start, "condition_undecided")
        self.conditions.append(_Condition(False, len(self.groups)))
        self.undecided = True

    def decide(self, name: str, end: int) -> tuple[bool | None, int]:
        """Whether the condition ``name`` holds (``None``: unknown) and where its test ends."""
        if name in ("iftrue", "iffalse"):
            return name == "iftrue", end
        if ("switch", name) in self.known:
            return self.known[("switch", name)][0], end  # type: ignore[index]
        words = re.compile(r"\s*\\([A-Za-z]+)").match(self.text, end)
        if words is not None and name == "ifdefined":
            return self.is_defined(name, words[1], end), words.end(1)
        if name == "ifx" and (tokens := _TWO_TOKENS.match(self.text, end)) is not None:
            one, two = (token.strip() if token[0] == "\\" else token.replace(_STOP, "") for token in tokens.groups())  # \ifx\relax#1\relax: is the argument empty?
            meanings = [self.meaning(one), self.meaning(two)]
            if one == two or meanings[0] == meanings[1] is not None:
                return True, tokens.end()
            commands = [m for m in meanings if isinstance(m, str) and _WORD.match(m)]
            if None not in meanings and (len(commands) < 2 or "\\relax" in commands):  # \le is \leq: nobody knows it of two commands
                return False, tokens.end()
            return None, tokens.end()
        test = _NUMBER_TESTS[name].match(self.text, end) if name in _NUMBER_TESTS else None
        return None, test.end() if test and _NUMBER_TESTS[name].fullmatch(self.plain(test[0])) else end  # a macro may hold more than the number

    def is_defined(self, condition: str, name: str, at: int) -> bool | None:
        if ("macro", name) in self.known or ("env", name) in self.known:
            return True
        if name in self.main.maybe or self.inputs is not None:  # in the main file nobody would see the entry
            return None
        known = name in self.defined or name in self.main.macros
        if not known and name not in self.own:  # nobody's name, or one of LaTeX or a package that is not known here
            self.report("\\" + condition + "\\" + name, at)
        return known

    def meaning(self, token: str) -> object:
        r"""What ``\ifx`` compares: a character, a command that stands for itself, or a definition. ``None``: nobody knows."""
        name = token[1:] if _WORD.match(token) else ""
        d = self.known.get(("macro", name), Definition("newcommand", "", 0, 0) if name == "empty" else None)
        if isinstance(d, Definition) and d.command.endswith("command") and d.default is None:
            return d.args, d.star if d.args else "", self.tokens(d.body)
        # a robust command, or one with an optional argument, is a command of its own whatever it prints
        return token if not name or d is not None or name in self.defined or name in self.by_command else None

    def tokens(self, text: str) -> str:
        r"""``text`` as TeX compares it: a blank line is ``\par``, several spaces are one, and none is behind a command, whose end is ``\0``: ``\a b`` is not ``\ab``."""
        text = re.sub(r"\n[ \t]*\n\s*", r" \\par ", self.source.store.written(text.replace(_STOP, "\0")))
        return re.sub(r"(\\[A-Za-z]+) ?\0?", "\\1\0", re.sub(r"\s+", " ", text))

    def branched(self, name: str, i: int) -> int:
        r"""How many arguments the condition ``name`` takes, its two branches with them; 0: none, it ends with ``\fi``. One that
        nobody knows is of the first kind when two groups or more follow it."""
        if name in _ENGINES:
            return 0
        i, count = _AFTER_WORD.match(self.text, i).end(), 0  # type: ignore[union-attr]
        if name in CHOICES:
            return CHOICES[name] + 2
        while name[:2] == "if" and name != "iff" and (group := read_group(self.text, i)) is not None:
            count, i = count + 1, _AFTER_WORD.match(self.text, group[1]).end()  # type: ignore[union-attr]
        return 0 if count < 2 or re.compile(r"\\(?:else|fi)(?![A-Za-z])").match(self.text, i) else count

    def choose(self, name: str, tested: list[str], at: int) -> bool | None:
        """Whether the condition ``name`` at ``at`` holds, whose branches are arguments; ``None``: unknown."""
        if self.text.startswith(("*", "["), skip_space(self.text, at + len(name) + 1)):  # \IfStrEq*, \IfSubStr[2]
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
            switch = self.plain(first).strip()
            value = self.known.get(("toggle", switch) if "toggle" in name else ("switch", "if" + switch), (None,))[0]  # type: ignore[index]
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

    def branch_end(self, i: int, *, stop_at_else: bool) -> tuple[str, int, int] | None:
        r"""``(word, start, end)`` of the ``\fi`` (or ``\else``) of the condition whose branch starts at ``i``."""
        depth = 0
        while (word := _TOKEN.search(self.text, i)) is not None:
            i = word.end()
            if word[1] == "newif":
                i = (re.compile(r"\s*\{?\s*\\if[A-Za-z]+").match(self.text, i) or word).end()
            elif word[1] in self.switches:
                depth += 1
            elif word[1] == "fi" and depth:
                depth -= 1
            elif word[1] == "fi" or (word[1] in ("else", "or") and stop_at_else and not depth):
                return word[1], word.start(), i
        return None
