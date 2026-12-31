r"""The numbers of a paper: one walk over its text that counts as LaTeX does.

LaTeX keeps the counters, how each is printed (``\thetable``), and what was counted last: ``\label`` takes that one, and
the end of a group or an environment brings back the one before. :func:`numbers` does the same, once, before any other
pass takes the text apart. It decides both which number a thing has and which thing a label belongs to; no other
pass counts or looks for labels. It leaves behind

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from orange_core.i18n import t
from orange_core.papers.build import MAIN_FILE
from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordmacros import definition_at
from orange_core.papers.wordscan import (
    PRIVATE,
    Argument,
    Call,
    Edit,
    calls,
    commands,
    read_arguments,
    separators,
)
from orange_core.papers.wordtables import LONGTABLES, TABLES, column_argument

if TYPE_CHECKING:
    from orange_core.papers.wordtex import Paper

__all__ = [
    "ALGORITHMS", "COUNTING", "FLOATS", "LISTS", "NUMBERED_MATH", "SECTIONS", "STYLE", "SUBFLOATS", "SUBFLOAT_COMMANDS", "Counted", "Label", "counted",
    "formula_rows", "label_name", "numbers", "read_options", "subfloat_title",
]  # fmt: skip

FLOATS = {
    "figure": "figure", "figure*": "figure", "wrapfigure": "figure", "table": "table", "table*": "table", "wraptable": "table",
    "sidewaysfigure": "figure", "sidewaysfigure*": "figure", "sidewaystable": "table", "sidewaystable*": "table",
}  # fmt: skip
SUBFLOATS = frozenset({"subfigure", "subfigure*", "subtable", "subtable*"})
SUBFLOAT_COMMANDS = {"subfloat": "oom", "subcaptionbox": "*omoom", "subfigure": "om", "subtable": "om"}
ALGORITHMS = frozenset({"algorithm", "algorithm*"})
NUMBERED_MATH = frozenset({"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray"})
LISTS = frozenset({"itemize", "itemize*", "enumerate", "enumerate*", "description", "description*", "tablenotes"})
SECTIONS = {"section": 1, "subsection": 2, "subsubsection": 3, "paragraph": 4, "subparagraph": 5}
# a venue class may define them: without a \newtheorem in the text Orange gives them a title and a counter
_THEOREMS = frozenset(
    "theorem lemma corollary proposition definition remark example assumption conjecture claim observation fact hypothesis problem notation".split()
)
STYLE = r"\\(arabic|roman|Roman|alph|Alph|fnsymbol|chinese)"
_ENUMS = ("enumi", "enumii", "enumiii", "enumiv")
# how LaTeX prints a counter ("prefix": what \ref has in front of it); any other one is \arabic
_FORMS = {
    "thepart": "\\Roman{part}", "thesubsection": "\\thesection.\\arabic{subsection}", "thesubsubsection": "\\thesubsection.\\arabic{subsubsection}",
    "theparagraph": "\\thesubsubsection.\\arabic{paragraph}", "thesubparagraph": "\\theparagraph.\\arabic{subparagraph}",
    "thesubfigure": "\\alph{subfigure}", "thesubtable": "\\alph{subtable}",
    "theenumii": "\\alph{enumii}", "theenumiii": "\\roman{enumiii}", "theenumiv": "\\Alph{enumiv}",
    "labelenumi": "\\theenumi.", "labelenumii": "(\\theenumii)", "labelenumiii": "\\theenumiii.", "labelenumiv": "\\theenumiv.",
    "prefixenumi": "", "prefixenumii": "\\theenumi", "prefixenumiii": "\\theenumi(\\theenumii)", "prefixenumiv": "\\prefixenumiii\\theenumiii",
}  # fmt: skip
_WITHIN = {
    "section": ["subsection"], "subsection": ["subsubsection"], "subsubsection": ["paragraph"], "paragraph": ["subparagraph"],
    "figure": ["subfigure"], "table": ["subtable"],
}  # fmt: skip
_COUNTERS = (
    "part", *SECTIONS, "figure", "table", "subfigure", "subtable", "equation", "parentequation", "algorithm", "lstlisting", "footnote", *_ENUMS, *_THEOREMS
)  # fmt: skip
_WITHOUT_ROWS = frozenset({"equation", "displaymath", "$$", "multline"})
_KEEPS_LABELS = frozenset({"align", "alignat", "flalign", "multline"})  # until a row has a number, also one of the next such formula
_TOKEN = re.compile("\\\\([A-Za-z]+)|\\\\.|[{}&]|\\$\\$|" + PRIVATE.pattern, re.S)
_FORM = re.compile(r"\\((?:the|label|prefix)[A-Za-z]+)\s*")
_STYLED = re.compile(STYLE + r"\s*\{\s*([^{}\\]+?)\s*\}")
_SHORT_LABEL = re.compile(r"\{[^{}]*\}|(?<![A-Za-z])[AaIi](?![A-Za-z])|1")  # [(i)], [Step 1:], but not [nosep]
_LABEL = re.compile(r"[^{}\\%#]+")
_CAPTION_PACKAGE = re.compile(  # it is loaded, also by a package that needs it, or the text could not do without
    r"\\usepackage\s*(?:\[[^\]]*\]\s*)?\{[^{}]*(?:caption|subfig|floatrow)"
    r"|\\(?:captionof|captionsetup|ContinuedFloat|subfloat|subcaption|subcaptionbox|phantomcaption|phantomsubcaption)(?![A-Za-z])|\\caption\*|\\begin\{sub(?:figure|table)"
)
_ENUMITEM = re.compile(r"\\usepackage\s*(?:\[[^\]]*\]\s*)?\{[^{}]*enumitem|\\begin\{enumerate\*?\}\s*\[[^\]]*=|\\setlist(?![A-Za-z])")
_LINE_COMMANDS = {"intertext": "m", "shortintertext": "m"}
_DEEPEST, _LONGEST = 100, 1000  # forms within forms, and what they print: nobody writes more, and it has to end


@dataclass
class Counted:
    """A thing LaTeX counts, or one that has only a title."""

    kind: str  # "section", "appendix", "figure", "table", "equation", "theorem", "item", "algorithm", "listing", "footnote", or "" for a counter of the paper
    number: str = ""  # what \ref prints; "": it is not counted
    shown: str = ""  # the number as it stands at the thing itself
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
    part: bool = False  # in a sub-float
    list: str = ""  # the counter of the innermost list, "" when it does not count
    depth: int = 0  # of the enumerations
    series: tuple[str, ...] = ()  # what goes on from this list
    display: bool = False  # in a formula of its own line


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
                out[key.strip()] = value[1:-1] if value.startswith("{") and value.endswith("}") else value
            start = i + 1
    return out


def subfloat_title(name: str, arguments: Sequence[Argument | None]) -> Argument | None:
    """The one of the arguments of a command of ``SUBFLOAT_COMMANDS`` that is printed as its title."""
    return arguments[2] if name == "subcaptionbox" else (name == "subfloat" and arguments[1]) or arguments[0]


def counted(style: str, n: int) -> str:
    """The number ``n`` in the style ``arabic``, ``roman``, ``alph``, ``Alph`` .. of LaTeX, which has no letter for zero."""
    if style == "arabic":
        return str(n)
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
    if style == "chinese" and n < 20:
        return ("十" if n >= 10 else "") + ("", *"一二三四五六七八九")[n % 10]
    return str(n)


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


def numbers(paper: Paper) -> None:
    """Count, and give each label the thing it stands for."""
    _Walk(paper).run()


class _Walk:
    def __init__(self, paper: Paper) -> None:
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
        self.closed = -1  # where the ``$$`` stands that ends a formula
        self.notes: dict[int, Counted] = {}  # the group of a footnote -> the note
        self.waiting: list[Label] = []  # the labels of the row that is being read
        texts = self.text, paper.prepared.generated.get(MAIN_FILE, "")
        self.no_early_labels, self.enumitem = (any(map(package.search, texts)) for package in (_CAPTION_PACKAGE, _ENUMITEM))
        self.captions: set[str] = set()  # of the float that is being read: "title", "above" and "below" for parts before and behind it
        self.last: dict[str, int] = {}  # a level of enumerations or a series -> its last number, for resume
        self.styles: dict[str, dict[str, str]] = {}  # the same -> its forms, for resume*
        self.anchors: dict[str, str] = {}  # link target -> label
        self.skip = 0  # where an argument ends that LaTeX does not carry out here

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
                    self.edits.append((at, skip_space(self.text, found.end(), newlines=False), self.shown(token)))
            elif at < self.skip:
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
            elif token == "\\[" or (token == "$$" and at != self.closed):
                self.brackets(found.end(), "\\]" if token == "\\[" else "$$")
            elif PRIVATE.match(token):
                self.private(at, token)
        while self.later:
            heapq.heappop(self.later)[2]()
        self.paper.theorems |= self.theorems.keys()
        self.paper.edit(self.edits)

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
        if self.groups and self.groups[-1][0] == "cell":
            self.scope = self.groups[-1][1]

    def after(self, offset: int, action: Callable[[], None]) -> None:
        heapq.heappush(self.later, (offset, next(self.order), action))

    def box(self, end: int) -> None:
        """A group from here to ``end``, which no brace shows."""
        self.groups.append(("box", self.scope))
        self.after(end, partial(self.leave, "box"))

    def private(self, at: int, char: str) -> None:
        item = self.paper.source.store.item(char)
        if item.kind == "group":  # of an environment of the author's own
            if item.words == "begin":
                self.groups.append(("own", self.scope))
            else:
                self.leave("own")
            self.gone(at, at + 1)
        elif item.kind == "definition" and (found := definition_at(item.source.text, 0)) is not None and not found.foreign:
            self.scope = self.scope._replace(formats={**self.scope.formats, found.name: found.body})
            if found.name in self.formats or found.name[3:] in self.values:
                self.gone(at, at + 1)

    def gone(self, start: int, end: int) -> None:
        self.edits.append((start, end, ""))

    def mark(self, at: int, thing: Counted) -> None:
        self.edits.append((at, at, self.paper.mark(thing)))

    # ---- counters and what they print

    def real(self, counter: str) -> str:
        return self.same.get(counter, counter)

    def step(self, counter: str) -> str:
        """One more; the result is what LaTeX prints for it."""
        real = self.real(counter)
        self.values[real] = self.values.get(real, 0) + 1
        below, seen = [real], {real}
        while below:
            for child in self.children.get(below.pop(), ()):
                if child not in seen:
                    self.values[child] = 0
                    below.append(child)
                    seen.add(child)
        return self.shown(self.printed(counter))

    def printed(self, counter: str) -> str:
        r"""``\thetable``. A name with a digit is no command: what it would stand for."""
        return "\\the" + counter if counter.isalpha() else self.form("the" + counter)

    def form(self, name: str) -> str:
        r"""What ``\thetable`` and the like are defined as."""
        return self.scope.formats.get(name, self.formats.get(name, "\\arabic{" + name.removeprefix("the") + "}"))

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
        return _STYLED.sub(lambda m: counted(m[1], self.values[self.real(m[2])]) if m[2] in self.values else m[0], self.unfolded(text))

    def everywhere(self, name: str, body: str) -> None:
        r"""A definition that LaTeX makes with ``\gdef``: no group ends it."""
        for scope in (self.scope, *(scope for _, scope in self.groups)):
            scope.formats.pop(name, None)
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
        number = self.step(counter)
        if command == "refstepcounter":
            title = next((title for title, own in self.theorems.values() if own == counter), "")
            kind = "theorem" if title else counter if counter in ("figure", "table", "equation", "algorithm") else self.section if counter in SECTIONS else ""
            self.scope = self.scope._replace(thing=Counted(kind, number, name=title))
        self.gone(at, end)

    def new_counter(self, at: int, end: int, _: str, name: Argument, parent: Argument | None) -> None:
        self.values[name.text.strip()] = 0
        if parent:
            self.children.setdefault(self.real(parent.text.strip()), []).append(name.text.strip())
        self.gone(at, end)

    def new_alias(self, at: int, end: int, _: str, name: Argument, other: Argument) -> None:
        self.alias(name.text.strip(), other.text.strip())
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

    @property
    def section(self) -> str:
        return "appendix" if self.appendix else "section"

    def start_appendix(self, at: int, end: int, _: str) -> None:
        self.appendix = True
        self.values["section"] = self.values["subsection"] = 0
        self.everywhere("thesection", "\\Alph{section}")
        self.gone(at, end)

    def not_here(self, argument: Argument | None) -> None:
        """LaTeX prints it elsewhere: what the short title of a heading or the columns of a table count does not count here."""
        if argument is not None:
            self.after(argument.start, lambda: setattr(self, "skip", argument.end))

    def for_bookmarks(self, _at: int, _end: int, _: str, _printed: Argument, plain: Argument) -> None:
        self.not_here(plain)

    def heading(self, at: int, end: int, name: str, star: Argument | None, short: Argument | None, title: Argument) -> None:
        self.not_here(short)
        heading = Counted("" if name == "part" else self.section)
        if star is None and SECTIONS.get(name, 0) <= self.values["secnumdepth"]:
            heading.number = self.step(name)
            self.scope = self.scope._replace(thing=heading)
        if name != "part":  # it stays as it is: only its labels need its number
            self.scope = self.scope._replace(named=heading)
            self.mark(title.start + 1, heading)

    def new_theorem(
        self, at: int, end: int, _: str, star: Argument | None, name: Argument, shared: Argument | None, title: Argument, parent: Argument | None
    ) -> None:  # fmt: skip
        env = name.text.strip()
        counter = "" if star else shared.text.strip() if shared else env
        self.theorems[env] = title.text, counter
        if counter:
            self.alias(env, counter)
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
        theorem = Counted("theorem", self.step(counter) if counter else "", name=title)
        self.scope = self.scope._replace(thing=theorem if counter else self.scope.thing, named=theorem)
        self.mark(found[1], theorem)

    # ---- environments

    def begin(self, at: int, end: int, _: str, environment: Argument) -> None:
        name = environment.text.strip()
        if name == "document":
            return
        if name == "restatable" and (found := read_arguments(self.text, end, "omm")) and (closing := self.closing(name, end)):
            note, theorem, _name = found[0]  # \begin{restatable}[note]{theorem}{name}
            name, end = theorem.text.strip(), found[1]
            self.edits += [(at, end, "\\begin{" + name + "}" + (self.text[note.start : note.end] if note else "")), (*closing, "\\end{" + name + "}")]
        self.groups.append((environment.text.strip(), self.scope))
        kind = name.removesuffix("*")
        if name in self.theorems or name in _THEOREMS:
            self.theorem(at, name, end)
        elif name in FLOATS or name in ALGORITHMS:
            self.float(FLOATS.get(name, "algorithm"))
        elif name in SUBFLOATS:
            self.part()
        elif name in LONGTABLES:  # it takes a number where it starts, with a caption or without
            table = Counted("table", self.step("table")) if name == "longtable" else None
            self.scope = self.scope._replace(float="longtable", thing=table)
        elif kind == "enumerate":
            self.enumeration(end)
        elif name in LISTS:
            self.scope = self.scope._replace(list="")
        elif kind == "algorithmic":  # a label in there names a line, which Word does not number
            self.scope = self.scope._replace(thing=None)
        elif name == "subequations":
            self.subequations()
        elif (kind in NUMBERED_MATH or kind == "displaymath") and (closing := self.closing(name, end)) is not None:
            self.display(kind, name != kind or kind == "displaymath", end, closing[0])
        elif kind == "lstlisting":
            self.listing(at, end)
        elif name in ("appendix", "appendices"):
            self.start_appendix(end, end, name)
        if name in TABLES:
            self.not_here(column_argument(self.text, name, end))
            self.groups.append(("cell", self.scope))

    def end(self, at: int, end: int, _: str, environment: Argument) -> None:
        name, counter = environment.text.strip(), self.scope.list
        if name == "subequations":
            self.values["equation"] = self.values["parentequation"]
        elif name.removesuffix("*") == "enumerate" and counter:
            for key in self.scope.series:
                self.last[key] = self.values[counter]
                self.styles[key] = {form: self.form(form) for form in ("label" + counter, "the" + counter, "prefix" + counter)}
        self.leave(name)

    def closing(self, name: str, at: int) -> tuple[int, int] | None:
        found = re.compile(r"\\end\s*\{\s*" + re.escape(name) + r"\s*\}").search(self.text, at)
        return None if found is None else found.span()

    def listing(self, at: int, end: int) -> None:
        """The caption and the label of a listing are options, which stand with the code behind one private character."""
        char = self.text[end : end + 1]
        source = self.paper.source.store.item(char).source.text if PRIVATE.match(char) else ""
        found = read_arguments(source, 0, "o")
        options = read_options(found[0][0].text) if found and found[0][0] else {}
        above = ""
        if "caption" in options:
            title = re.sub(r"^\s*\[[^\]]*\]", "", options["caption"])
            listing = Counted("listing", self.step("lstlisting"), title=title)
            self.scope = self.scope._replace(thing=listing, named=listing)
            above = "\\par " + t("papers.word.caption.listing", self.paper.language, n=listing.number) + title + "\n"
        if _LABEL.fullmatch(options.get("label", "")):
            label = self.new_label(options["label"])
            self.own(label)
            above = "\\label{" + label.anchor + "}" + above
        self.edits.append((at, at, above))

    # ---- floats and captions

    def float(self, kind: str) -> None:
        """The package caption lets a label before the caption have no number: LaTeX prints ``??``. Without the package it
        has that of the section, like any label before a number."""
        self.captions = set()
        kind = kind if kind in ("figure", "table", "algorithm") else ""
        self.scope = self.scope._replace(float=kind, part=False, thing=None if self.no_early_labels else self.scope.thing)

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
            part = self.step("sub" + kind)
            caption = Counted(kind, self.shown("\\the" + kind) + part, shown=part if part.startswith("(") else f"({part})", part=part.strip("()"))
        elif kind == "longtable" and self.scope.thing is not None:
            caption = replace(self.scope.thing, missing={})  # one number, and a title for each
        else:
            self.count_float(part=False)
            caption = Counted(kind, self.shown("\\the" + kind))
        self.scope = self.scope._replace(thing=caption, named=caption)
        return caption

    def caption(self, at: int, end: int, name: str, star: Argument | None, short: Argument | None, title: Argument) -> None:
        self.not_here(short)
        if name == "subcaption":
            self.part()
        if self.scope.float and star is None and (self.scope.float != "longtable" or self.scope.thing is not None):
            self.mark(title.start + 1, self.titled())

    def caption_of(self, at: int, end: int, name: str, star: Argument | None, kind: Argument, short: Argument | None, title: Argument) -> None:
        self.float(kind.text.strip())
        self.caption(at, end, name, star, short, title)

    def caption_setup(self, _at: int, _end: int, _: str, only_for: Argument | None, options: Argument) -> None:
        if only_for is None and (kind := read_options(options.text).get("type")):
            self.float(kind)

    def phantom(self, at: int, end: int, name: str) -> None:
        """A number without a title: the picture shows it."""
        if self.scope.float:
            if name == "phantomsubcaption":
                self.part()
            self.titled()
            self.gone(at, end)

    def continued(self, at: int, end: int, _: str, star: Argument | None) -> None:
        self.captions = set() if star else {"continued"}
        self.gone(at, end)

    def part_command(self, _at: int, end: int, name: str, *arguments: Argument | None) -> None:
        r"""``\subfloat[caption]{picture}`` and its kin."""
        if self.scope.float:
            self.box(end)
            self.part()
            caption, picture = subfloat_title(name, arguments), arguments[-1]
            if name != "subcaptionbox" or arguments[0] is None:
                mark = self.paper.mark(self.titled())
                at = caption.start + 1 if caption else picture.start  # type: ignore[union-attr]
                self.edits.append((at, at, mark if caption else "[" + mark + "]"))
            if name == "subcaptionbox":  # a label belongs into its title
                self.after(picture.start, lambda: setattr(self, "scope", self.scope._replace(thing=None)))  # type: ignore[union-attr]

    def footnote(self, _at: int, _end: int, name: str, number: Argument | None, text: Argument | None = None) -> None:
        if number is None and name != "footnotetext":
            self.step("footnote")
        if text is not None:  # its number is the one Word gives it: see _references
            self.notes[text.start] = Counted("footnote")
            self.mark(text.start + 1, self.notes[text.start])

    # ---- lists

    def enumeration(self, end: int) -> None:
        r"""``\begin{enumerate}``: the package enumitem puts what ``label=`` and ``ref=`` say in place of the forms of the counter."""
        found = read_arguments(self.text, end, "o")
        options = read_options(found[0][0].text) if found and found[0][0] else {}
        depth = self.scope.depth + 1
        counter = _ENUMS[min(depth, 4) - 1]
        label, the, prefix = "label" + counter, "the" + counter, "prefix" + counter

        def form(text: str) -> str:
            return re.sub(STYLE + r"\*", lambda m: m[0][:-1] + "{" + counter + "}", text)

        forms = dict(self.scope.formats)
        own = options.get("label")
        short = next(iter(options), "")
        if "label*" in options:
            own = ("\\label" + self.scope.list if self.scope.list else "") + options["label*"]
        elif own is None and not options.get(short):
            styles = {"A": "Alph", "a": "alph", "I": "Roman", "i": "roman", "1": "arabic"}
            letter = next((m for m in _SHORT_LABEL.finditer(short) if m[0] in styles), None)
            own = None if letter is None else short[: letter.start()] + "\\" + styles[letter[0]] + "*" + short[letter.end() :]
        if own is not None:
            own = re.sub(r"\\" + the + r"(?![A-Za-z])", lambda _: self.unfolded("\\" + the), form(own))
            forms |= {label: own, the: "\\" + label, prefix: ""}
        elif self.enumitem:  # a \theenumi defined in the list comes too late for its label, and only for that
            forms[label] = self.unfolded("\\" + label)
        series = options.get("resume") or options.get("resume*") or counter
        if "resume*" in options:
            forms |= self.styles.get(series, {})
        if "ref" in options:
            forms |= {the: form(options["ref"]), prefix: ""}
        start = self.whole(options.get("start", "1"))
        self.values[counter] = 0 if start is None else start - 1
        if start is None and found and found[0][0]:
            self.paper.issue(found[0][0].start, "command_skipped", token="start=" + options["start"])
        if "resume" in options or "resume*" in options:
            self.values[counter] = self.last.get(series, 0)
        keys = (series, counter, options.get("series", series))
        self.scope = self.scope._replace(formats=forms, list=counter, depth=depth, series=keys)

    def item(self, at: int, end: int, _: str, own: Argument | None) -> None:
        counter = self.scope.list
        if own is not None:  # LaTeX does not count it, and sets the label in a box
            self.box(end)
        elif counter:
            self.step(counter)
            label = self.unfolded("\\label" + counter)
            number = self.shown("\\prefix" + counter + "\\the" + counter)
            thing = Counted("item", number, self.shown(label), form=label.replace("{" + counter + "}", "*"), n=self.values[counter])
            self.scope = self.scope._replace(thing=thing)
            self.mark(at + len("\\item"), thing)

    # ---- formulas

    def subequations(self) -> None:
        number = self.step("equation")
        self.values["parentequation"], self.values["equation"] = self.values["equation"], 0
        forms = {**self.scope.formats, "theparentequation": number, "theequation": number + "\\alph{equation}"}
        self.scope = self.scope._replace(thing=Counted("equation", number), formats=forms)

    def brackets(self, start: int, mark: str) -> None:
        end = next((found.start() for found in _TOKEN.finditer(self.text, start) if found[0] == mark), None)
        if end is not None:
            self.closed = end
            self.groups.append((mark, self.scope))
            self.display("$$" if mark == "$$" else "displaymath", True, start, end)
            self.after(end, partial(self.leave, mark))

    def display(self, kind: str, starred: bool, start: int, end: int) -> None:
        """A formula: each row is counted where it ends."""
        body = self.text[start:end]
        kept, self.waiting = self.waiting, [] if kind in ("equation", "displaymath", "$$", "eqnarray") else self.waiting
        if kind == "equation" and not starred and next(commands(body, {"tag"}), None) is None:  # LaTeX counts it here
            self.scope = self.scope._replace(thing=Counted("equation", self.step("equation")))
        self.scope = self.scope._replace(display=True)
        if kind not in _WITHOUT_ROWS:
            self.groups.append(("cell", self.scope))
        for a, b, _, always, _ in formula_rows(body, kind):
            self.after(start + b, partial(self.row, kind, starred, start + a, start + b, always))
        if kind in ("$$", "eqnarray"):  # not of amsmath: a label that waits does not see them
            self.after(end, lambda: self.waiting.extend(kept))

    def row(self, kind: str, starred: bool, start: int, end: int, always: bool) -> None:
        self.cell()
        row = self.text[start:end]
        tags = list(calls(row, {"tag": "*m"}))
        silent = next(commands(row, {"nonumber", "notag"}), None) is not None
        thing, shown = None, ""
        if tags:
            thing = Counted("equation", self.shown(tags[-1].args[1].text))
            shown = thing.number if tags[-1].args[0] else f"({thing.number})"
        elif kind == "equation" and not starred:
            thing, shown = self.scope.thing, "(" + self.shown("\\theequation") + ")"
        elif kind == "eqnarray" or (not starred and not silent and (always or row.strip())):
            thing = Counted("equation", self.step("equation"))
            shown = f"({thing.number})"
        if not tags and thing is not None and (silent or starred):  # the label has the number all the same
            self.values["equation"] -= 1
            shown = ""
        if thing is not None:
            self.scope = self.scope._replace(thing=thing)
            if shown:
                thing.shown = shown
                self.paper.counts["equations"] += 1
                self.mark(start, thing)
        if thing is not None or kind not in _KEEPS_LABELS:
            for label in self.waiting:
                self.own(label)
            self.waiting = []


_COMMANDS: dict[str, tuple[str, Callable[..., None]]] = {  # the arguments of each, and what it does
    "begin": ("m", _Walk.begin), "end": ("m", _Walk.end), "label": ("om", _Walk.label), "item": ("o", _Walk.item), "tabularnewline": ("", _Walk.cell),
    "appendix": ("", _Walk.start_appendix), "part": ("*om", _Walk.heading), **dict.fromkeys(SECTIONS, ("*om", _Walk.heading)),
    "caption": ("*om", _Walk.caption), "subcaption": ("*om", _Walk.caption), "captionof": ("*mom", _Walk.caption_of), "captionsetup": ("om", _Walk.caption_setup),
    "phantomcaption": ("", _Walk.phantom), "phantomsubcaption": ("", _Walk.phantom), "ContinuedFloat": ("*", _Walk.continued),
    **{name: (shape, _Walk.part_command) for name, shape in SUBFLOAT_COMMANDS.items()},
    "footnote": ("om", _Walk.footnote), "tablefootnote": ("om", _Walk.footnote), "footnotetext": ("om", _Walk.footnote), "footnotemark": ("o", _Walk.footnote),
    "texorpdfstring": ("mm", _Walk.for_bookmarks),
    "newtheorem": ("*momo", _Walk.new_theorem), "newcounter": ("mo", _Walk.new_counter),
    "newaliascnt": ("mm", _Walk.new_alias), "aliascntresetthe": ("m", _Walk.alias_form),
    "setcounter": ("mm", _Walk.set_counter), "addtocounter": ("mm", _Walk.set_counter),
    "stepcounter": ("m", _Walk.step_counter), "refstepcounter": ("m", _Walk.step_counter),
    **dict.fromkeys(("numberwithin", "counterwithin", "counterwithout"), ("*omm", _Walk.within)),
    **dict.fromkeys(("arabic", "roman", "Roman", "alph", "Alph", "fnsymbol", "chinese"), ("m", _Walk.styled)),
}  # fmt: skip
COUNTING = frozenset(_COMMANDS)
