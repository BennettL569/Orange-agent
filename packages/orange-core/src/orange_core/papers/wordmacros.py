r"""The macros of a paper, expanded the way TeX does it: one pass from left to right.

No macro is left to pandoc: a macro can hide a table, a label, a condition or a formula that the passes have
to see, and which one does cannot be told from its body alone. The pass reads the text like TeX: the
replacement of a macro is put in front of the rest and read again, definitions hold until their group
ends, a condition that is known drops the branch not taken. Scopes, definitions inside arguments and
bodies, and macros that open or close environments then work without rules of their own. Only what sets the
form of a number (``\\thetable``) stays in the text, as one private character (``Store``), for the passes; another
one stands where its group ends (:attr:`Definition.ended`). Which ``\\if..`` words are conditions the text does not
say when the template defines them; reading it once before tells (:func:`expand`).

Not TeX, on purpose: what cannot be expanded (missing arguments, endless macros, conditions on numbers) is
reported and left visible. ``\def``, ``\let``, ``\global`` and names with ``@`` are not known here: the
source check refuses them in the text of a paper.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_right
from collections.abc import Callable, Container, Iterator
from dataclasses import dataclass, field

from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordscan import Argument, Origin, Source, Store, between, grows, read_arguments
from orange_core.papers.wordunits import UNIT_COMMANDS, UNIT_NAMES, written_unit

__all__ = ["DEFINERS", "Definition", "definition_at", "expand"]

_ENVIRONMENTS = frozenset({"newenvironment", "renewenvironment"})
_XPARSE = frozenset({"NewDocumentCommand", "RenewDocumentCommand", "ProvideDocumentCommand", "DeclareDocumentCommand"})
DEFINERS = _ENVIRONMENTS | _XPARSE | {
    "newcommand", "renewcommand", "providecommand", "DeclareRobustCommand", "DeclareMathOperator", "DeclarePairedDelimiter", "DeclareSIUnit",
}  # fmt: skip
# how LaTeX prints a counter: redefined it is no macro of the text, the passes read it
_NUMBER_FORMS = re.compile(r"the[A-Za-z]+|labelenumi{1,3}v?")
# defined in every paper: by LaTeX itself, or by Orange in the preamble
_LATEX = frozenset(
    "textbf textit emph texttt textrm textsc textsuperscript footnote footnotemark title author maketitle documentclass par cite ensuremath mathbf mathcal "
    "mathrm frac sqrt sum begin end section subsection subsubsection paragraph appendix label ref pageref caption item centering hspace vspace newpage "
    "clearpage mbox parbox relax empty ov ovn orangeraw orangedisclosure orangedisclosuretext todo".split()
)
_COMMON = _LATEX | frozenset("citep citet url href mathbb bm boldsymbol".split())
# these fail when the name is taken: before them it was free
_NEW = frozenset({"newcommand", "NewDocumentCommand", "newenvironment", "DeclareMathOperator"})
_CONDITIONS = frozenset(
    "if ifcat ifnum ifdim ifodd ifvmode ifhmode ifmmode ifinner ifvoid ifhbox ifvbox ifx ifeof iftrue iffalse ifcase ifdefined "
    "ifcsname iffontchar".split()
)
# these take a text for each case as an argument: of amssymb, ifthen, babel and etoolbox
_CHOICES = frozenset(
    "iff ifthenelse iflanguage ifbool iftoggle ifdef ifcsdef ifundef ifcsundef ifdefmacro ifcsmacro ifdefparam ifcsparam ifdefprefix ifcsprefix "
    "ifdefprotected ifcsprotected ifdefltxprotect ifcsltxprotect ifdefempty ifcsempty ifdefvoid ifcsvoid ifdefequal ifcsequal ifdefstring ifcsstring "
    "ifdefstrequal ifcsstrequal ifdefcounter ifcscounter ifltxcounter ifdeflength ifcslength ifdefdimen ifcsdimen ifstrequal ifstrempty ifblank ifnumcomp "
    "ifnumequal ifnumgreater ifnumless ifnumodd ifdimcomp ifdimequal ifdimgreater ifdimless ifboolexpr ifboolexpe ifinlist ifinlistcs".split()
)
_GROUP_WORDS = {"bgroup": "{", "begingroup": "{", "egroup": "}", "endgroup": "}"}
# how many arguments a command takes that may stand there without braces
_TAKES = dict.fromkeys(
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
_TABLES = frozenset({"tabular", "tabular*", "tabularx", "longtable", "longtable*", "array"})
_LEAVE = "\U0010fffd"  # stands behind the end part of an environment: its group ends there
_STOP = "\U0010fffc"  # between a control word that ends a body and a space of the text: that space prints
_LINE_START = re.compile(r"(?:^|\n)[ \t]*$")
_WIDE = "[\u2e80-\u9fff\uff00-\uff60—…]"
_TOKEN = re.compile(r"\\([A-Za-z]+)|\\.|[{}&]|" + _LEAVE + "|" + _STOP, re.S)
_WORD = re.compile(r"\\([A-Za-z]+)")
_OWN_IF = re.compile(r"\\(?:" + "|".join(DEFINERS) + r")\s*\*?\s*\{?\s*\\(if[A-Za-z]+)")  # a macro with the name of a condition
_NEW_IF = re.compile(r"\\newif\s*\{?\s*\\(if[A-Za-z]+)")
_NAMED = {"newif": 1, "ifdefined": 1, "ifx": 2}  # so many tokens behind it are only named, not run
_CHARACTERS = ("\\bgroup", "\\egroup", "\\sp", "\\sb", "\\tabularnewline")  # words that mean a character or \\
_ONE_NAMED = re.compile(r"\s*\{?\s*(?:\\(?:[A-Za-z]+|.)|#\d|[^\\])?", re.S)
_ASKS = re.compile(r"\\(?:ifdefined|undefined)(?![A-Za-z])")  # whether a name is free
_SETTERS = {"setboolean": "", "setbool": "", "booltrue": "true", "boolfalse": "false"}  # what they set a switch to; "": their second argument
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
    long: bool = False  # as TeX says it: an argument may hold a paragraph end

    @property
    def ended(self) -> int:
        """So many definitions of ``name`` end here. A ``\\providecommand`` is never kept, so it can stand for that."""
        return int(self.body) if self.command == "providecommand" and self.body.isdecimal() else 0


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
    found = Definition(command, name.strip().removeprefix("\\"), i, at)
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
        found.long = found.args > 0 and not star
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


def _definitions(text: str) -> list[Definition]:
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
    return {word[1] for word in _TOKEN.finditer(d.body) if word[1]} - {inner.name for inner in _definitions(d.body)}


def _joined(pieces: list[str], spaces: str = "") -> str:
    """``spaces``: what stands between a control word and a word behind a space, which prints. Anything else may be its argument."""
    out = ""
    for piece in pieces:
        prints = piece[:1].isspace() and (piece.isspace() or piece.lstrip()[0].isalnum())
        out += " " + piece if grows(out, piece) else spaces + piece if spaces and prints and grows(out, "a") else piece
    return out


def _branches(text: str, names: Container[str], start: int = 0, end: int = sys.maxsize) -> Iterator[re.Match[str]]:
    r"""The words of ``text`` that open (those of ``names``), divide or end a condition."""
    while (word := _TOKEN.search(text, start, end)) is not None:
        start = word.end()
        if word[1] in names or word[1] in ("else", "fi"):
            yield word
        for _ in range(_NAMED.get(word[1], 0)):
            start = _ONE_NAMED.match(text, start).end()  # type: ignore[union-attr]


def _takes_texts(text: str, i: int) -> bool:
    """Whether two groups stand behind the word that ends at ``i``: it may be a command that takes a text for each case."""
    first = read_group(text, skip_space(text, i))
    return first is not None and read_group(text, skip_space(text, first[1])) is not None


def _taken(text: str, i: int, count: int) -> tuple[list[str], int] | None:
    """``count`` arguments at ``i`` and their end; without braces one is a single token."""
    out: list[str] = []
    while len(out) < count:
        at = skip_space(text, i)
        at = skip_space(text, at + 1) if text.startswith(_STOP, at) else at
        group = read_group(text, at)
        token = re.compile(r"(?!\\(?:begin|end|par)(?![A-Za-z]))(?:\\(?:[A-Za-z]+|.)|[^\s{}\\])").match(text, at)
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
    saved: dict[tuple[str, str], object] = field(default_factory=dict)  # what stood there before
    kept: list[str] = field(default_factory=list)  # the names of the definitions in it that stay in the text
    argument: bool = False  # of a command that is not known here: whether it runs what is in it nobody can tell


@dataclass
class _Condition:
    known: bool
    token: str
    divided: bool = False  # it had its \\else


def expand(source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None]) -> Source:
    r"""``source`` with its macros expanded. ``handled``: the commands Orange rewrites itself, which are known to be
    defined; ``report``: called with a token that could not be read as TeX does, its place and the code of the entry.

    The conditions of TeX and those of a ``\newif`` are certain. Another ``\if..`` word is one, of the template, when an ``\else`` or a ``\fi`` is left
    over without it. A macro can bring those, so the text is expanded for it, as often as there are such words."""
    text = source.text
    sure, new = _CONDITIONS | set(_NEW_IF.findall(text)), frozenset[str]()
    others = set(re.findall(r"\\(if[A-Za-z]+)", text)) - sure - _CHOICES - set(_OWN_IF.findall(text))
    doubtful: set[str] = set()
    while others or _ASKS.search(text) is not None:
        trial = _Expansion(Source(text, source.lines, Store(source.store.items[:])), handled, lambda *_: None, sure, others=others)
        trial.run()
        if trial.found is None:
            new = frozenset(trial.free)
            break
        name, texts = trial.found
        sure, others = sure | {name}, others - {name}
        doubtful |= {name} if texts else set()
    return _Expansion(source, handled, report, sure, others=doubtful, new=new).run()


class _Expansion:
    def __init__(self, source: Source, handled: frozenset[str], report: Callable[[str, Origin, str], None], switches: Container[str], *,
                 others: Container[str] = (), new: Container[str] = ()) -> None:  # fmt: skip
        self.source, self.defined = source, handled | _COMMON
        self.switches, self.new = switches, new  # the names of the conditions; those that are free before the paper defines them
        self.others = others  # \\if.. words that may be conditions or, among the ``switches``, may be none
        self.met: list[tuple[str, bool]] = []  # those read so far, and whether they may take their texts as arguments
        self.found: tuple[str, bool] | None = None  # the one that is a condition: reading stops there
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
        # in force: "macro", "env", "switch", "type", and "unsure" for a name that an unknown command may have defined
        self.known: dict[tuple[str, str], object] = {}
        self.ended: list[str] = []  # the kept definitions of the groups that just ended
        self.open: list[int] = []  # characters behind each replacement that is being read
        self.budget = _MAX_INSERTED
        self.endless: dict[str, bool] = {}
        self.reported: set[tuple[Origin, str, int]] = set()
        self._report = report
        self.argument = -1  # so many characters are behind the last argument of an unknown command
        self.format = -1  # so many are left at the format of a \\multicolumn whose count is being read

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
            self.ended += group.kept
            for key, value in group.saved.items():
                if value is None:
                    self.known.pop(key, None)
                else:
                    self.known[key] = value
                self.endless.clear()
            for what, name in group.saved if group.argument else ():
                if what in ("macro", "env", "unsure"):
                    self.set("unsure", name, True)
                elif what == "switch" and (what, name) in self.known:
                    self.set(what, name, (None,))
            if group.kind == kind:
                return group

    def marked(self, start: int, end: int) -> int:
        r"""Reading goes on at ``end``, behind what ended a group at ``start``. Before that stands which forms of numbers ended with it."""
        names, self.ended = self.ended, []
        if not names:
            return end
        marks = ""
        for name in dict.fromkeys(names):
            text = "\\providecommand{\\" + name + "}{" + str(names.count(name)) + "}"
            marks += self.source.store.put("ended", Source(text, [self.place(start)], self.source.store))
        return self.put(start, start, marks) + len(marks) + end - start

    def define(self, d: Definition) -> str:
        """``d`` holds from here on: ``"gone"``, or ``"kept"`` when a pass or the reader needs it."""
        known = ("macro", d.name) in self.known
        if d.command == "renewcommand" and not known and _NUMBER_FORMS.fullmatch(d.name):
            if self.groups:
                self.groups[-1].kept.append(d.name)
            return "kept"
        if d.command != "providecommand" or not (known or d.name in self.defined):
            self.set("env" if d.command in _ENVIRONMENTS else "macro", d.name, d)
            if ("unsure", d.name) in self.known and d.command != "providecommand":
                self.set("unsure", d.name, False)
            if d.command in _NEW and not self.conditions and all(group.kind != "{" for group in self.groups):  # else it proves nothing
                self.free.add(d.name)
        return "kept" if d.foreign else "gone"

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
        if name is None or name == "tabularnewline":
            if found[0] == "{" and len(self.text) - start == self.format:
                self.format = -1
                return self.column_spec(read_arguments(self.text, start, "m")[0][0])  # type: ignore[index,arg-type]
            if found[0] == "{":
                self.groups.append(_Group("{", self.place(start), argument=self.is_argument(start)))
            elif found[0] == "}":
                group = self.leave("{")
                if group is None:
                    return self.lone(start, end)
                end = self.marked(start, end)
                if group.argument:
                    self.argument = len(self.text) - end
                return end
            elif found[0] == _LEAVE:
                self.leave("env end")
                end = self.marked(start, end)
                return self.drop(end - 1, end)
            elif found[0] == _STOP:
                self.write(start)
                word = re.search(r"\\([A-Za-z]+)$", self.tail) if grows(self.tail, "a") else None
                self.text = ("" if word is None or word[1] in _TAKES or word[1] in _NO_SPACE else "{}") + self.text[end:]
                self.at = 0
                return 0
            elif found[0] in ("&", "\\\\", "\\tabularnewline") and self.groups and self.groups[-1].kind == "cell":
                self.leave("cell")
                self.groups.append(_Group("cell"))
                return self.marked(start, end)
            return end
        if name in _GROUP_WORDS:
            brace = _GROUP_WORDS[name]
            self.groups.append(_Group("{", self.place(start))) if brace == "{" else self.leave("{")
            i = self.put(start, _AFTER_WORD.match(self.text, end).end(), brace)  # type: ignore[union-attr]
            return self.marked(i, i + 1)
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
        if name == "unless" and (word := re.compile(r"\s*\\(if[A-Za-z]+)").match(self.text, end)) is not None and word[1] in self.switches:
            return self.condition(self.drop(start, word.start(1) - 1), word.end(), word[1], unless=True)
        if name == "newif" or name in self.switches or name in ("else", "fi") or self.switch(name) is not None:
            return self.condition(start, end, name)
        if name in self.others:
            self.met.append((name, _takes_texts(self.text, end)))
        if name in _SETTERS and (given := _taken(self.text, end, 1 if _SETTERS[name] else 2)) is not None:
            switch, value = given[0][0].strip(), _SETTERS[name] or self.plain(given[0][1]).strip()
            if self.switch(switch + value) is not None:
                return self.put(start, given[1], "\\" + switch + value)
            if ("switch", "if" + switch) in self.known:
                self.set("switch", "if" + switch, (None,))
        if name in ("begin", "end"):
            return self.environment(start, end, name)
        if name in _MERGES:
            end = self.with_braces(end, _MERGES[name])
            if name == "multicolumn" and (arguments := read_arguments(self.text, end, "mm")) is not None:
                self.format = len(self.text) - arguments[0][1].start  # type: ignore[union-attr]
            return end
        if name == "includegraphics":
            return self.picture_options(end)
        d = self.known.get(("macro", name))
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
        if self.known.get(("unsure", name)):
            self.report("\\" + name, start)
        body = self.filled(d.body, arguments[0])
        if body[:1] in ("^", "_") and (self.tail + self.text[self.at : start]).rstrip()[-1:] in ("^", "_"):  # K^\inv
            body = "{" + body + "}"
        return self.put(start, arguments[1], body)

    def braced(self, end: int, name: str) -> int:
        r"""``\hat\vx``, ``\textbf\ours``: the macro is the whole argument, not the first token of its body."""
        i = read_arguments(self.text, end, "*o")[1]  # type: ignore[index]
        found = self.arguments(Definition(name, name, end, end, args=_TAKES[name]), i)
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

    def is_argument(self, start: int) -> bool:
        """Whether the brace at ``start`` opens an argument of a command that is not known here."""
        last = len(self.text) - self.argument
        if self.argument >= 0 and 0 <= last <= start and not self.text[last:start].strip():
            return True
        before = (self.tail + self.text[self.at : start])[-200:].rstrip()
        while before.endswith("]"):
            before = before[: max(0, before.rfind("["))].rstrip()
        before, _, word = before.removesuffix("*").rstrip().rpartition("\\")
        if not word.isalpha() or (len(before) - len(before.rstrip("\\"))) % 2:  # text, also behind \\
            return False
        return word not in self.defined and word not in _TAKES

    def filled(self, body: str, args: list[str]) -> str:
        body = re.sub(rf"(?<={_WIDE})\n[ \t]*(?={_WIDE})", "", self.source.store.opened(body))
        body = re.sub(r"\n[ \t]*", " ", re.sub(r"\n[ \t]*\n\s*", r"\\par ", body))
        pieces = re.split(r"((?<!\\)(?:\\\\)*(?:##|#[1-9]))", body)  # not \#1, but \\#1
        for n in range(1, len(pieces), 2):
            before, number = pieces[n][:-2], pieces[n][-1]
            pieces[n] = before + ("#" if number == "#" else args[int(number) - 1] if int(number) <= len(args) else "")
        return _joined(pieces, _STOP)

    def environment(self, start: int, end: int, word: str) -> int:
        group = read_group(self.text, skip_space(self.text, end))
        if group is None:
            return end
        name, end = group[0].strip(), group[1]
        if name == "document":
            return self.close(start) if word == "end" and self.groups else end
        if word == "end":
            own = next((g for g in reversed(self.groups) if g.kind == name), None)
            if own is None:
                return self.lone(start, end)
            if own.end_body is None:
                last = next(g for g in reversed(self.groups) if g is own or (g.end_body is None and g.kind not in ("{", "cell", "env end")))
                if last is not own:  # both branches of a condition began one
                    self._report("\\begin{" + last.kind + "}", last.place, "group_not_closed")
                    return self.put(start, start, "\\end{" + last.kind + "}")
                self.leave(name)
                return self.marked(start, end)
            own.kind = "env end"  # the group ends behind the end part
            return self.put(start, end, self.filled(own.end_body, []) + _LEAVE)
        d = self.known.get(("env", name))
        if isinstance(d, Definition):
            arguments = self.arguments(d, end)
            again = re.search(r"\\begin\s*\{" + re.escape(name) + r"\}", d.body) is not None
            if arguments is not None and not again and len(self.open) < _MAX_NESTING and self.budget > 0:
                self.groups.append(_Group(name, self.place(start), d.end_body))
                return self.put(start, arguments[1], self.filled(d.body, arguments[0]))
            self.report(name, start)
        elif self.known.get(("unsure", name)):
            self.report(name, start)
        self.groups.append(_Group(name, self.place(start)))
        if name in _TABLES:
            spec = read_arguments(self.text, end, "mom" if name in ("tabular*", "tabularx") else "om")
            self.groups.append(_Group("cell"))
            if spec is not None:
                return self.column_spec(spec[0][-1])  # type: ignore[arg-type]
        return end

    def close(self, start: int) -> int:
        r"""The groups still open at ``\end{document}``: LaTeX prints such a paper, pandoc refuses it."""
        for group in self.groups:
            if group.kind != "cell":
                self._report("{" if group.kind == "{" else "\\begin{" + group.kind + "}", group.place, "group_not_closed")
        braces = "}" * sum(group.kind == "{" for group in self.groups)
        self.groups.clear()
        return self.put(start, start, braces) + len(braces)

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
                i += 1
        return spec.start if text == spec.text else self.put(spec.start, spec.end, "{" + text + "}")

    def picture_options(self, end: int) -> int:
        r"""``width=\plotwidth``: pandoc reads no macro there."""
        for option in (read_arguments(self.text, end, "*oo") or ([], end))[0][1:]:
            if option is not None and (text := self.plain(option.text)) != option.text:
                return self.put(option.start, option.end, "[" + text + "]") + len(text) + 2
        return end

    def plain(self, text: str, units: frozenset[str] = frozenset()) -> str:
        """``text`` with its macros without arguments. ``units``: names that mean something else there, unless the paper declares them."""
        for _ in range(3):
            pieces, last = [], 0
            for word in _TOKEN.finditer(text):
                d = self.known.get(("macro", word[1]))
                if isinstance(d, Definition) and not d.args and not d.foreign and (word[1] not in units or d.command == "DeclareSIUnit"):
                    pieces += [text[last : word.start()], d.body]
                    last = word.end()
            text = _joined([*pieces, text[last:]])
        return text

    # ---- conditions

    def switch(self, name: str) -> str | None:
        r"""The condition that ``name`` sets: ``\ifanon`` for ``\anontrue`` and ``\anonfalse``."""
        value = next((x for x in ("true", "false") if name.endswith(x)), None)
        switch = None if value is None else "if" + name.removesuffix(value)
        return switch if ("switch", switch) in self.known else None

    def condition(self, start: int, end: int, name: str, *, unless: bool = False) -> int:
        decided = all(c.known for c in self.conditions)
        if name == "newif":
            word = re.compile(r"\s*\{?\s*\\(if[A-Za-z]+)\s*\}?").match(self.text, end)
            if word is None:
                return end
            self.set("switch", word[1], (False,))
            return self.drop(start, word.end())
        if name in ("else", "fi"):
            now = self.conditions[-1] if self.conditions else None
            if now is None or (name == "else" and now.divided):  # that of a condition only the template knows
                self.found = next((word for word in reversed(self.met) if not word[1]), self.met[-1] if self.met else None)
                return end
            if name == "fi" or now.known:
                self.conditions.pop()
            now.divided = True
            if not now.known:
                return end
            if name == "fi":
                return self.drop_word(start, end)
            other = self.branch_end(end, stop_at_else=False)
            if other is None:
                self.report(now.token, start)
                return end
            return self.skip(start, end, other)
        if (switch := self.switch(name)) is not None and name not in self.switches:
            self.set("switch", switch, (name.endswith("true") if decided else None,))
            return self.drop_word(start, end)
        value, end = self.decide(name, end)
        value = value if value is None else value != unless
        other = self.branch_end(end, stop_at_else=True)
        if value is None or other is None:
            self.report("\\" + name, start)
            self.conditions.append(_Condition(False, "\\" + name))
            return self.drop(start, end) if name == "ifx" else end
        if value:
            self.conditions.append(_Condition(True, "\\" + name))
            return self.drop(start, end) if name == "ifx" else self.drop_word(start, end)
        if other[0] == "else":
            self.conditions.append(_Condition(True, "\\" + name, divided=True))
        return self.skip(start, end, other)

    def skip(self, start: int, branch: int, other: tuple[str, int, int]) -> int:
        """Drop the test at ``start`` with the branch at ``branch`` and the word ``other`` that ends it."""
        for word in _branches(self.text, self.others, branch, other[1]) if self.others else ():
            if word[1] in self.switches:
                self.report(word[0], word.start())
            elif word[1] in self.others:
                self.met.append((word[1], _takes_texts(self.text, word.end())))
        return self.drop_word(start, other[2])

    def decide(self, name: str, end: int) -> tuple[bool | None, int]:
        """Whether the condition ``name`` holds (``None``: unknown) and where its test ends."""
        end = _AFTER_WORD.match(self.text, end).end()  # type: ignore[union-attr]
        if name in ("iftrue", "iffalse"):
            return name == "iftrue", end
        if ("switch", name) in self.known:
            return self.known[("switch", name)][0], end  # type: ignore[index]
        if name not in ("ifdefined", "ifx") or (one := self.compared(end)) is None:
            return None, end
        if name == "ifdefined":
            return (self.is_defined(one[0], end, name), one[1]) if _WORD.match(one[0]) else (None, end)
        if (two := self.compared(one[1])) is None:
            return None, end
        if one[0] == two[0]:
            return True, two[1]
        if "\\undefined" in (one[0], two[0]):
            other = one[0] if two[0] == "\\undefined" else two[0]
            known = self.is_defined(other, end, name) if _WORD.match(other) else True
            return None if known is None else not known, two[1]
        if any(x[0] != "\\" or x == "\\\\" for x in (one[0], two[0])) and {one[0], two[0]}.isdisjoint(_CHARACTERS):
            return False, two[1]  # any other character and \\ are like nothing else
        meanings = self.meaning(one[0]), self.meaning(two[0])
        return None if None in meanings else meanings[0] == meanings[1], two[1]

    def compared(self, at: int) -> tuple[str, int] | None:
        """The token at ``at``, and where the next one starts."""
        token = re.compile(rf"{_STOP}*(\\(?:[A-Za-z]+|.)|\s+|[^\s\\])", re.S).match(self.text, at)
        if token is None:
            return None
        return token[1], _AFTER_WORD.match(self.text, token.end()).end() if _WORD.match(token[1]) else token.end()  # type: ignore[union-attr]

    def is_defined(self, token: str, at: int, condition: str) -> bool | None:
        """Whether the control word ``token`` is defined here. What only the template and its packages can tell is assumed, and reported."""
        name = token[1:]
        if self.known.get(("unsure", name)):
            return None
        if name in _LATEX or not {("macro", name), ("env", name), ("switch", name)}.isdisjoint(self.known) or self.switch(name) is not None:
            return True
        if name in self.new:
            return False
        self.report("\\" + condition + token, at)
        return name in self.defined

    def meaning(self, token: str) -> tuple | None:
        r"""What ``\ifx`` compares of ``token``; ``None``: not known. One of LaTeX itself, and a macro that TeX stores with its own name, equals no other."""
        d = self.known.get(("macro", token[1:])) if token[0] == "\\" else None
        if self.known.get(("unsure", token[1:])):
            return None
        if not isinstance(d, Definition):
            return (False, 0, []) if token == "\\empty" else (token,) if token[1:] in _LATEX else None
        if d.default is not None or d.command not in ("newcommand", "renewcommand", "providecommand"):
            return (token,)
        body = re.sub(r"\n[ \t]*(?=\n)", r"\n\\par ", d.body)  # an empty line
        tokens = re.findall(r"(\\[A-Za-z]+|\\\s)\s*|(\\.|.)", re.sub(r"\s+", " ", body))
        return d.long, d.args, tokens

    def branch_end(self, i: int, *, stop_at_else: bool) -> tuple[str, int, int] | None:
        r"""``(word, start, end)`` of the ``\fi`` (or ``\else``) of the condition whose branch starts at ``i``."""
        depth = 0
        for word in _branches(self.text, self.switches, i):
            if word[1] in self.switches:
                depth += 1
            elif word[1] == "fi" and depth:
                depth -= 1
            elif word[1] == "fi" or (stop_at_else and not depth):
                return word[1], word.start(), word.end()
        return None
