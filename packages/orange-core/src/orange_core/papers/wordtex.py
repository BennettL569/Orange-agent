r"""Prepare the checked LaTeX sources for the one-way Word export.

:func:`flatten` joins the sources into one text without comments (:mod:`~orange_core.papers.wordscan`), expands
its macros (:mod:`~orange_core.papers.wordmacros`) and runs the passes below. Each pass
makes one kind of construct explicit that pandoc would lose or leave without a number; tables have their own
module (:mod:`~orange_core.papers.wordtables`). A pass describes its changes as edits and never pads them:
``Source.edit`` keeps neighbours apart and the lines right. What a pass does not know stays as it is, and
pandoc's log or the comparison of the words reports it.
"""

from __future__ import annotations

import itertools
import re
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from orange_core.i18n import t
from orange_core.papers.build import BuildIssue, Prepared, render_main
from orange_core.papers.cite import convert_citations, find_citations
from orange_core.papers.texscan import _RANGE_REF_COMMANDS, _SINGLE_REF_COMMANDS, skip_space
from orange_core.papers.wordmacros import _TAKES, Definition, definition_at, expand
from orange_core.papers.wordscan import (
    DIMEN,
    GLUE,
    Argument,
    Call,
    Edit,
    Env,
    Origin,
    Source,
    Store,
    calls,
    commands,
    environments,
    group_end,
    in_formula,
    math_mask,
    math_spans,
    normalised,
    private_items,
    read_arguments,
    row_end,
    separators,
)  # fmt: skip
from orange_core.papers.wordtables import (
    LONGTABLES,
    TABLE_COMMANDS,
    TABLES,
    column_count,
    formula_cells,
    line_ends,
    tables,
)

__all__ = ["WORD_TEMPLATE", "Paper", "WordFigure", "WordSource", "flatten"]

WORD_TEMPLATE = r"""\documentclass{article}
@@ORANGE_HEADER@@
\title{@@ORANGE_TITLE@@}
\author{@@ORANGE_AUTHORS@@}
\begin{document}
\maketitle
@@ORANGE_ABSTRACT@@
@@ORANGE_KEYWORDS@@

@@ORANGE_BODY@@
@@ORANGE_BACKMATTER@@
\end{document}
"""

_FLOATS = {
    "figure": "figure", "figure*": "figure", "wrapfigure": "figure", "table": "table", "table*": "table", "wraptable": "table",
    "sidewaysfigure": "figure", "sidewaysfigure*": "figure", "sidewaystable": "table", "sidewaystable*": "table",
}  # fmt: skip
_SUBFLOATS = frozenset({"subfigure", "subfigure*", "subtable", "subtable*"})
_ALGORITHMS = frozenset({"algorithm", "algorithm*"})
_NUMBERED_MATH = frozenset({"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray"})
_AS_SOURCE = _ALGORITHMS | {
    "algorithmic", "algorithmic*", "tikzpicture", "tikzpicture*", "lstlisting", "lstlisting*", "minted", "minted*", "picture", "picture*",
    "pspicture", "pspicture*", "pgfpicture", "axis", "semilogxaxis", "semilogyaxis", "loglogaxis", "circuitikz", "forest",
}  # fmt: skip
_LISTS = frozenset({"itemize", "itemize*", "enumerate", "enumerate*", "description", "description*", "tablenotes"})
_TEXT = {name: "m" for name in ("text", "textrm", "textbf", "textit", "textsf", "texttt", "textnormal", "mbox", "intertext", "shortintertext")}
_SIZES = ("tiny", "scriptsize", "footnotesize", "small", "normalsize", "large", "Large", "LARGE", "huge", "Huge")
# environments that only set the page -> their arguments
_WRAPPERS = {
    "threeparttable": "o", "tablenotes": "o", "multicols": "mo", "multicols*": "mo", "adjustbox": "om", "sloppypar": "", "samepage": "",
} | dict.fromkeys(_SIZES, "")  # fmt: skip
_CAPTIONED_BOXES = {"minipage": "ooom", "center": "", "flushleft": "", "flushright": ""}
_FLOAT_BOXES = {"minipage": "ooom", "threeparttable": "o"}  # in a float they tell what belongs together, until it is split
# boxes -> the shape of their arguments; the last one is the content
_BOXES = {
    "resizebox": "*mmm", "scalebox": "mom", "fbox": "m", "mbox": "m", "framebox": "oom", "makebox": "oom", "raisebox": "moom",
    "rotatebox": "omm", "textls": "om", "rlap": "m", "llap": "m", "parbox": "ooomm", "colorbox": "omm", "fcolorbox": "ommm", "adjustbox": "mm",
}  # fmt: skip
_SUBFLOAT_COMMANDS = {"subfloat": "oom", "subcaptionbox": "*omoom", "subfigure": "om", "subtable": "om"}
# what only sets the page: with arguments, or followed by what a pattern reads
_LAYOUT = {
    "vspace": "*m", "captionsetup": "om", "rule": "omm", "phantom": "m", "hphantom": "m", "vphantom": "m", "linebreak": "o",
    "nolinebreak": "o", "pagebreak": "o", "nopagebreak": "o", "hrulefill": "", "dotfill": "",
    "addcontentsline": "mmm", "phantomsection": "", "markboth": "mm", "index": "m", "definecolor": "ommm", "colorlet": "omom",
} | dict.fromkeys(
    "smallskip medskip bigskip smallbreak medbreak bigbreak strut centering arraybackslash noindent indent raggedright raggedleft justifying Centering "
    "RaggedRight RaggedLeft newpage clearpage "
    "cleardoublepage vfill hfill relax ignorespaces unskip".split(), ""
)  # fmt: skip
_LAYOUT_TAILS = {
    **dict.fromkeys(("itemsep", "parskip", "topsep", "parsep", "tabcolsep", "partopsep", "labelsep", "labelwidth", "parindent"), re.compile(rf"\s*=?\s*{GLUE}")),
    **dict.fromkeys(("kern", "mkern"), re.compile(rf"\s*{GLUE}[ \t]?")),
    "vskip": re.compile(rf"\s*{GLUE}"),
    **dict.fromkeys(("setlength", "addtolength"), re.compile(r"\s*(?:\{\s*\\[A-Za-z]+\s*\}|\\[A-Za-z]+)\s*\{[^{}]*\}")),
    **dict.fromkeys(
        ("setcounter", "addtocounter"), re.compile(r"\s*\{(?:page|tocdepth|(?:dbl)?topnumber|bottomnumber|totalnumber)\}\s*\{[^{}]*\}")
    ),
    "looseness": re.compile(r"\s*=?\s*[+-]?\d+"),
    "color": re.compile(r"\s*(?:\[[^][]*\])?\s*\{[^{}]*\}[ \t]*"),
}
_SPACES = {"quad": "", "qquad": "", "enspace": "", "thinspace": "", "hspace": "*m"}
_THIN_SPACES = {";": "\\,", ":": "\\,", ">": "\\,", "!": ""}
# commands pandoc does not know: it takes a star, an option, a number or a group behind them for theirs, and drops it. What is
# no switch prints its argument, plainly
_BARE = frozenset(_SIZES) | frozenset(
    "par bf it sl sc rm sf tt em bfseries mdseries itshape slshape scshape upshape rmfamily sffamily ttfamily normalfont normalcolor "
    "boldmath unboldmath selectfont protect leavevmode sloppy fussy allowbreak nobreak singlespacing onehalfspacing doublespacing "
    "ce smash leftline rightline textquote".split()
)
_HSKIP = re.compile(rf"[ \t]*(?P<amount>{DIMEN})(?P<stretch>(?:\s*(?:plus|minus)\s*{DIMEN})*)[ \t]?")
_SYMBOLS = {
    "checkmark": "✓", "Checkmark": "✓", "XSolidBrush": "✗", "dag": "†", "ddag": "‡", "textdaggerdbl": "‡", "qed": "□", "textperiodcentered": "·",
    "nobreakspace": "~", "textemdash": "—", "textendash": "–", "textbar": "|", "textpm": "±", "texttimes": "×", "textrightarrow": "→",
    "textleftarrow": "←", "textuparrow": "↑", "textdownarrow": "↓", "textasteriskcentered": "*", "textellipsis": "…", "texteuro": "€",
    "textperthousand": "‰", "texttrademark": "™", "textdegree": "°", "degree": "°", "textcelsius": "°C", "textohm": "Ω", "textdiv": "÷", "textlnot": "¬",
    "textminus": "−", "textasciigrave": "\\`{}", "textunderscore": "\\_", "textlangle": "⟨", "textrangle": "⟩", "textnumero": "№", "textordmasculine": "º",
    "textordfeminine": "ª", "th": "þ", "TH": "Þ", "dh": "ð", "DH": "Ð", "dj": "đ", "DJ": "Đ", "ng": "ŋ", "NG": "Ŋ", "SS": "SS", "BibTeX": "BibTeX",
    "S": "§", "P": "¶", "copyright": "©", "pm": "±",  # \\pm: outside of a formula it stands in a column of numbers (S)
}  # fmt: skip
_DINGS = {"51": "✓", "52": "✓", "55": "✗", "56": "✗"} | {str(172 + n): ch for n, ch in enumerate("①②③④⑤⑥⑦⑧⑨⑩❶❷❸❹❺❻❼❽❾❿➀➁➂➃➄➅➆➇➈➉➊➋➌➍➎➏➐➑➒➓")}
_ACCENTS = frozenset("'`^\"~=uv")
_DOTLESS = re.compile(r"\s*(?:\{\s*\\([ij])\s*\}|\\([ij])(?![A-Za-z])[ \t]*)")
_BULLETS = frozenset(r"- -- --- * • $*$ $-$ $\bullet$ $\cdot$ $\circ$ $\ast$ $\star$ \textbullet \textendash \textemdash".split())
_POSITION = re.compile(r"\s*\[\s*[tbc]?\s*\]")
_MATH_FONTS = {"rm": "mathrm", "bf": "mathbf", "it": "mathit", "cal": "mathcal", "sf": "mathsf", "tt": "mathtt"}
_MATH_NAMES = {
    "mathbbm": "\\mathbb", "nicefrac": "\\frac", "cfrac": "\\frac", "dbinom": "\\binom", "tbinom": "\\binom", "textsc": "\\text", "textnormal": "\\text",
    "hbox": "\\text", "hphantom": "\\phantom", "thinspace": "\\,", "negthinspace": "\\!", "thickspace": "\\;", "degree": "{}^{\\circ}", "textdegree": "{}^{\\circ}",
    "S": "\\text{§}", "P": "\\text{¶}", "copyright": "\\text{©}", "operatornamewithlimits": "\\operatorname*", "vcentcolon": ":",
} | dict.fromkeys(("mathrlap", "mathllap", "mathclap", "mathnormal", "smash", "mathstrut", "strut", "allowbreak", "nobreak"), "")  # fmt: skip
_SECTIONS = {"section": "*om", "subsection": "*om", "subsubsection": "*om"}
_COUNTING = _SECTIONS | {"appendix": "", "setcounter": "mm", "addtocounter": "mm", "stepcounter": "m", "refstepcounter": "m", "numberwithin": "*mm", "counterwithin": "*mm"}
# a venue class may define them: without a \newtheorem in the text Orange gives them a title and a counter
_THEOREMS = frozenset(
    "theorem lemma corollary proposition definition remark example assumption conjecture claim observation fact hypothesis problem notation".split()
)
_REFERENCES = {name: "*m" for name in _SINGLE_REF_COMMANDS} | {name: "*mm" for name in _RANGE_REF_COMMANDS} | {"vpageref": "*oom", "subref": "*m"}
_CAPTIONS = {"caption": "*om", "subcaption": "*om"}
_ORANGE = {"ov": "m", "ovn": "m", "orangeraw": "m", "orangedisclosure": "", "orangedisclosuretext": ""}
_SPACE = re.compile(r"(?:\\[ \\]|\\par(?![A-Za-z])|[ \t\u2003])*")
_SPACE_BEFORE = re.compile(r"(?:\\[ \\]|\\par(?![A-Za-z])|\s)+$")
_LABEL = re.compile(r"[^{}\\%#\s]+")
_LABEL_CALL = re.compile(r"\\label\s*\{[^{}]*\}")
_RELATIVE_WIDTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)?\s*\\(linewidth|textwidth|columnwidth|hsize)")
_FIXED_LENGTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)\s*(cm|mm|in|pt|bp|pc|em|px)?")
# commands taken for defined, by \ifdefined (with an entry) and \providecommand; not those of a class (\IEEEPARstart)
_HANDLED = frozenset().union(
    TABLE_COMMANDS, _BOXES, _SUBFLOAT_COMMANDS, _LAYOUT, _LAYOUT_TAILS, _SPACES, _SYMBOLS, _MATH_NAMES, _COUNTING, _REFERENCES, _CAPTIONS, _ORANGE,
    {"begin", "end", "label", "captionof", "item", "includegraphics", "paragraph", "subparagraph", "tag", "nonumber", "notag", "intertext",
     "shortintertext", "newtheorem", "todo", "ding", "hskip", "texorpdfstring", "footnotemark", "footnotetext"},
)  # fmt: skip


@dataclass
class WordFigure:
    n: int
    path: str
    file: str
    source_file: str | None
    source_line: int | None


@dataclass
class WordSource:
    tex: str
    line_map: list[tuple[str | None, int | None]]
    figures: list[WordFigure]
    issues: list[BuildIssue]
    counts: dict[str, int]


@dataclass
class _Target:
    """What a label stands for."""

    kind: str
    number: str
    title: str
    name: str = ""  # of a theorem
    part: str = ""  # of a sub-figure: what \\subref prints
    missing: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # "number", "title": the entries for references in it, once resolved


@dataclass
class Paper:
    """The text on its way through the passes, and what they found out."""

    prepared: Prepared
    source: Source
    issues: list[BuildIssue] = field(default_factory=list)
    figures: list[WordFigure] = field(default_factory=list)
    targets: dict[str, _Target] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {"equations": 0, "figures": 0, "tables": 0, "layout_ignored": 0})
    counters: set[str] = field(default_factory=lambda: {"figure", "table", "equation", "algorithm", *_SECTIONS})  # those Orange counts
    shared: deque[str] = field(default_factory=deque)  # the numbers of the theorems that count with the equations
    subfig: bool = False  # \\subfloat of that package: \\subref prints (a), otherwise a

    @property
    def text(self) -> str:
        return self.source.text

    @property
    def language(self) -> str:
        return self.prepared.toml.paper_language

    @property
    def zh(self) -> bool:
        return self.language.startswith("zh")

    def edit(self, edits: Iterable[Edit]) -> None:
        self.source.edit(edits)

    def report(self, origin: Origin, code: str, *, key: str | None = None, token: str | None = None, detail: str | None = None) -> None:
        written = self.source.store.written
        self.issues.append(BuildIssue(
            severity="warning", stage="word", code=code, file=origin[0], line=origin[1], key=key,
            token=None if token is None else written(token), detail=None if detail is None else written(detail),
        ))  # fmt: skip

    def issue(self, offset: int, code: str, **about: str) -> None:
        self.report(self.source.place(offset), code, **about)

    def register(self, labels: Iterable[Call], target: _Target) -> None:
        target.title = _LABEL_CALL.sub("", target.title)
        for call in labels:
            if _LABEL.fullmatch(_key(call)):
                self.targets[_key(call)] = target

    def definitions(self) -> Iterator[tuple[int, Definition]]:
        """The definitions that are still in the text, and where they end, each as the one character at that offset."""
        for offset, source in private_items(self.source, "definition", "ended"):
            found = definition_at(source.text, 0)
            if found is not None:
                yield offset, found


def _key(label: Call) -> str:
    return _name(label.args[0].text)


def _name(label: str) -> str:
    """A label without the spaces LaTeX allows in it: Word knows none in the name of a link target."""
    return re.sub(r"\s+", "_", label.strip())


def _labels(text: str, start: int = 0, end: int | None = None) -> list[Call]:
    return [c for c in calls(text, {"label": "m"}) if start <= c.start and c.end <= (len(text) if end is None else end)]


def _label_after(text: str, i: int) -> list[Call]:
    at = skip_space(text, i)
    found = read_arguments(text, at + 6, "m") if re.compile(r"\\label(?![A-Za-z])").match(text, at) else None
    return [] if found is None else [Call(at, "label", *found)]


def _anchor(label: Call) -> str:
    return "\\hypertarget{" + _key(label) + "}{}"


def _options(text: str) -> dict[str, str]:
    """``key=value`` options; the commas and signs in braces are not theirs."""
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


def _counted(style: str, n: int) -> str:
    """The number ``n`` in the style ``arabic``, ``roman``, ``alph``, ``Alph`` .. of LaTeX."""
    if style in ("alph", "Alph") and 0 < n <= 26:
        return chr((96 if style == "alph" else 64) + n)
    if style in ("roman", "Roman") and n > 0:
        out = ""
        for mark, value in (("c", 100), ("xc", 90), ("l", 50), ("xl", 40), ("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1)):
            out += mark * (n // value)
            n %= value
        return out if style == "roman" else out.upper()
    if style == "chinese" and 0 < n < 20:
        return ("十" if n >= 10 else "") + ("", *"一二三四五六七八九")[n % 10]
    return str(n)


class _Numbers:
    """The counters of LaTeX, read again from the text in the order of the document: headings, ``\\appendix``,
    ``\\setcounter``, ``\\renewcommand{\\thefigure}``, until its group ends, and ``\\numberwithin``. Offsets must not go back."""

    def __init__(self, paper: Paper, within: Mapping[str, str] = {}) -> None:
        self.values: dict[str, int] = {}
        self.formats: dict[str, str] = {}
        self.before: dict[str, list[str | None]] = {}  # the formats that each definition replaced
        self.appendix = False
        self.within = {"subsection": "section", "subsubsection": "subsection", **within}
        events: list[tuple[int, Call | Definition]] = [(at, d) for at, d in paper.definitions() if d.name.startswith("the")]
        events += [(call.start, call) for call in calls(paper.text, _COUNTING)]
        self.events = deque(sorted(events, key=lambda e: e[0]))

    def step(self, counter: str, offset: int) -> str:
        self.at(counter, offset)
        self._step(counter)
        return self.shown(counter)

    def at(self, counter: str, offset: int) -> str:
        while self.events and self.events[0][0] <= offset:
            _, event = self.events.popleft()
            if isinstance(event, Definition):
                self._define(event.name.removeprefix("the"), event)
            elif event.name == "appendix":
                self.appendix = True
                self.formats.pop("section", None)
                self.values["section"] = 0
                self._reset("section")
            elif event.name in _SECTIONS:
                if event.args[0] is None:
                    self._step(event.name)
            elif event.name in ("stepcounter", "refstepcounter"):
                self._step(event.args[0].text.strip())
            elif event.name in ("numberwithin", "counterwithin"):
                child, parent = (x.text.strip() for x in event.args[1:])
                self.within[child] = parent
                if event.args[0] is None:
                    self.formats.pop(child, None)
                else:  # it only starts again
                    self.formats.setdefault(child, "\\arabic{" + child + "}")
            elif (value := _whole(event)) is not None:
                name = event.args[0].text.strip()
                self.values[name] = value + (self.values.get(name, 0) if event.name == "addtocounter" else 0)
        return self.shown(counter)

    def _define(self, counter: str, d: Definition) -> None:
        before = self.before.setdefault(counter, [])
        if not d.ended:
            before.append(self.formats.get(counter))
            self.formats[counter] = d.body
            return
        for _ in range(min(d.ended, len(before))):
            if (old := before.pop()) is None:
                self.formats.pop(counter, None)
            else:
                self.formats[counter] = old

    def _step(self, counter: str) -> None:
        self.values[counter] = self.values.get(counter, 0) + 1
        self._reset(counter)

    def _reset(self, parent: str, seen: tuple[str, ...] = ()) -> None:
        for child in [c for c, p in self.within.items() if p == parent and c not in (parent, *seen)]:
            self.values[child] = 0
            self._reset(child, (parent, *seen))

    def shown(self, counter: str, seen: tuple[str, ...] = ()) -> str:
        if counter in seen:  # counters that name each other; LaTeX has no answer either
            return ""
        seen = (*seen, counter)
        value = self.values.get(counter, 0)
        if counter in self.formats:
            text = re.sub(r"\\the([A-Za-z]+)\s*", lambda m: self.shown(m[1], seen), self.formats[counter])
            return re.sub(r"\\(arabic|roman|Roman|alph|Alph)\s*\{([A-Za-z]+)\}", lambda m: _counted(m[1], self.values.get(m[2], 0)), text)
        if counter == "section" and self.appendix:
            return _counted("Alph", max(value, 1))
        parent = self.within.get(counter)
        return (self.shown(parent, seen) + "." if parent and parent not in seen else "") + str(value)


def _whole(call: Call) -> int | None:
    r"""The number of ``\setcounter{..}{number}``, or of ``\stepcounter{..}``."""
    value = call.args[1].text.strip() if len(call.args) > 1 else "1"
    return int(value) if re.fullmatch(r"-?\d+", value) else None


# ---- the passes, in the order they run


def _ensured_formulas(paper: Paper) -> None:
    r"""``\ensuremath{..}`` as ``$..$``, or as a group inside of a formula: no pass after this one knows it. Then ``\xspace``."""
    while found := list(calls(paper.text, {"ensuremath": "m"})):
        modes, edits, done = _modes(paper.text, formulas=formula_cells(paper.text)), [], 0
        for call in found:
            if call.start < done:  # inside of another one
                continue
            content, done = call.args[0], call.end
            mark = ("{", "}") if modes[call.start] == _MATH else ("$", "$")
            edits += [(call.start, content.start + 1, mark[0]), (content.end - 1, content.end, mark[1])]
        paper.edit(edits)
    if spaces := [at for at, _ in private_items(paper.source, "xspace")]:
        modes = _modes(paper.text, formulas=formula_cells(paper.text))
        paper.edit((at, at + 1, "" if modes[at] == _MATH else "\\ ") for at in spaces)


def _values_and_citations(paper: Paper) -> None:
    values = paper.prepared.values.by_key()
    disclosure = next(
        (d.body for _, d in _definitions_of(paper.prepared.disclosure.tex) if d.name == "orangedisclosuretext"), ""
    )
    edits: list[Edit] = []
    for call in calls(paper.text, _ORANGE):
        if not call.args:
            edits.append((call.start, call.end, disclosure))
        elif call.name == "orangeraw":
            edits.append((call.start, call.end, call.args[0].text))
        elif (value := values.get(_key(call))) is not None:
            edits.append((call.start, call.end, value.number + (value.unit if call.name == "ov" else "")))
    paper.edit(edits)
    text = paper.text
    paper.edit([(c.start, c.end, convert_citations(text[c.start : c.end], "\\citep")) for c in find_citations(text) if c.problem is None and c.keys])
    label = t("papers.tex.todo_label", paper.language)
    paper.edit([(c.start, c.end, "\\textbf{[" + label + ": " + c.args[1].text + "]}") for c in calls(paper.text, {"todo": "om"})])


def _definitions_of(text: str) -> Iterator[tuple[int, Definition]]:
    for offset, _ in commands(text, {"newcommand"}):
        found = definition_at(text, offset)
        if found is not None:
            yield offset, found


def _shown_as_source(paper: Paper) -> None:
    """Algorithms and drawings: the caption with its number, then the LaTeX source, which no later pass can see."""
    text, edits, numbers = paper.text, [], _Numbers(paper)
    done = 0
    for env in environments(text, _AS_SOURCE):
        if env.start < done:
            continue
        done = env.end
        inside = text[env.start : env.end]
        titles = list(calls(inside, _CAPTIONS))
        captions = [_LABEL_CALL.sub("", call.args[2].text) for call in titles]
        steps = environments(inside, {"algorithmic", "algorithmic*"})  # a label in there names a line, which Word does not number
        labels = [x for x in _labels(inside) if not any(e.holds(x.start) for e in steps)]
        if titles and titles[0].args[0] is None and env.name in _ALGORITHMS:
            number = numbers.step("algorithm", env.start + titles[0].start)
            paper.register(labels, _Target("algorithm", number, captions[0]))
            captions[0] = t("papers.word.caption.algorithm", paper.language, n=number) + captions[0]
        anchors = "".join(_anchor(label) for label in labels if _key(label) in paper.targets)
        above = "".join(f"\\par {caption}\n" for caption in captions)
        paper.issue(env.start, "environment_as_source", detail=env.name)
        stored = paper.source.store.put("source", paper.source.part(env.start, env.end))
        edits.append((env.start, env.end, anchors + above + "\n\\begin{verbatim}\n" + stored + "\n\\end{verbatim}\n"))
    paper.edit(edits)


def _pictures(paper: Paper) -> None:
    edits: list[Edit] = []
    for call in calls(paper.text, {"includegraphics": "*oom"}):
        path = call.args[3].text.strip()
        n = len(paper.figures) + 1
        paper.figures.append(WordFigure(n, path, f"fig-{n}", *paper.source.place(call.start)))
        kept, ignored = [], []
        for key, value in _options(",".join(x.text for x in call.args[1:3] if x)).items():
            written = f"{key}={value}" if value else key
            size = _picture_size(key, value) if key in ("width", "height") else value
            if key in ("width", "height", "scale", "keepaspectratio") and size is not None:
                kept.append(f"{key}={size}" if size else key)
            else:
                ignored.append(written)
        if ignored:
            paper.issue(call.start, "figure_option_ignored", token=path, detail=", ".join(ignored))
        edits.append((call.start, call.end, "\\includegraphics" + ("[" + ",".join(kept) + "]" if kept else "") + "{fig-" + str(n) + ".png}"))
    paper.edit(edits)


def _picture_size(key: str, value: str) -> str | None:
    """A length as pandoc reads it; ``None`` when it could not."""
    fixed, relative = _FIXED_LENGTH.fullmatch(value), _RELATIVE_WIDTH.fullmatch(value) if key == "width" else None
    if fixed is None and relative is None:
        return None
    number = ((fixed or relative)[1] or "").removesuffix(".")  # type: ignore[index]
    number = "0" + number if number.startswith(".") else number
    if fixed is not None:
        return number + ("pt" if fixed[2] == "bp" else fixed[2] or "")
    return number + ("\\textwidth" if relative[2] == "textwidth" else "\\linewidth")  # type: ignore[index]


def _layout(paper: Paper) -> None:
    text = paper.text
    math, envs = math_mask(text), environments(text)
    in_table = [(e.body_start, e.body_end) for e in environments(text, TABLES)]
    between_rows = [(call.start, call.end) for call in calls(text, {"noalign": "m"})]
    for offset, _ in itertools.islice(commands(text, {"color"}), 1):  # once for the paper
        paper.issue(offset, "colour_lost", token="\\color")
    edits: list[Edit] = [(e.start, e.end, "") for e in envs if e.name == "comment"]
    kinds: dict[int, tuple[Call, str]] = {}  # the captions after a \\captionsetup{type=table} or a \\captionof{table}: each is one
    typed: dict[int, str] = {}
    for call in calls(text, {"captionsetup": "om", "captionof": "*mom"}):
        options = _options(call.args[1].text) if call.name == "captionsetup" else {"type": call.args[1].text.strip()}
        if options.get("labelformat") == "empty" or not options.keys().isdisjoint(("name", "figurename", "tablename")):  # Word shows the label Orange counts
            paper.issue(call.start, "command_skipped", token=text[call.start : call.end])
        kind = options.get("type", options.get("type*", "")) if call.name == "captionof" or call.args[0] is None else ""
        holder = next((e for e in reversed(envs) if e.holds(call.start)), None)
        owner = _caption_owner(envs, call.start)
        if kind in ("figure", "table") and (owner is None or owner.name in _FLOATS):
            if call.name == "captionsetup":
                typed[call.start] = "\\captionsetup{" + kind + "}"  # for _captionof, which takes it away
            later = calls(text, {"caption": "*"}, call.end, group_end(text, call.end, holder.body_end if holder else len(text)))
            kinds.update((c.start, (c, kind)) for c in later if _caption_owner(envs, c.start) == owner)
    edits += line_ends(text)
    edits += [(c.start, c.end, "\\captionof" + ("*" if c.args[0] else "") + "{" + kind + "}") for c, kind in kinds.values()]

    def left_out(offset: int) -> bool:
        return any(a < offset < b for a, b in between_rows)

    for offset, name in commands(text, _LAYOUT_TAILS):
        found = _LAYOUT_TAILS[name].match(text, offset + 1 + len(name))
        if found is not None and not left_out(offset):
            edits.append((offset, found.end(), ""))
    for call in calls(text, _LAYOUT):
        if left_out(call.start) or (math[call.start] and call.name in ("phantom", "hphantom")):
            continue
        new = ""
        if call.name == "rule" and all(re.match(r"\s*[+-]?\s*[0.]*[1-9\\]", length.text) for length in call.args[1:]):
            paper.issue(call.start, "command_skipped", token=text[call.start : call.end])
        elif call.name in ("phantom", "hphantom"):
            new = "" if any(a <= call.start < b for a, b in in_table) else "\\ "
        elif call.name in ("newpage", "clearpage", "cleardoublepage"):
            new = "\\par "
        elif call.name in ("hfill", "hrulefill", "dotfill"):
            new = "\\ "
        elif call.name == "captionsetup":
            new = typed.get(call.start, "")
        edits.append((call.start, call.end, new))
    paper.counts["layout_ignored"] += sum(paper.source.place(edit[0])[0] is not None for edit in edits)
    stars = [at + 2 for at, _ in commands(text, {"\\"}) if text.startswith("*", at + 2)]  # `\\*`: no page break here
    paper.edit([*edits, *((at, row_end(text, at), "") for at in stars)])
    colours = [call for call in calls(paper.text, {"rowcolors": "*ommm"}) if not any(e.holds(call.start) for e in environments(paper.text, TABLES))]
    for call in colours[:1]:
        paper.issue(call.start, "command_skipped", token="\\rowcolors")
    paper.edit([(call.start, call.end, "") for call in colours])


def _notes(paper: Paper) -> None:
    r"""``\footnotemark`` and its ``\footnotetext{..}`` as one ``\footnote``: those with the same number belong together, as LaTeX
    counts them; without numbers, and as many of the one as of the other, in their order."""
    every = list(calls(paper.text, {"footnote": "om", "tablefootnote": "om", "footnotemark": "o", "footnotetext": "om"}))
    numbers: dict[int, str] = {}
    count = 0
    for call in every:
        given = call.args[0].text.strip() if call.args[0] else None
        count += given is None and call.name != "footnotetext"
        numbers[call.start] = str(count) if given in (None, "\\value{footnote}") else given  # type: ignore[assignment]
    marks, texts = ([c for c in every if c.name == name and c.args[0] is None] for name in ("footnotemark", "footnotetext"))
    if len(marks) == len(texts):
        numbers.update((note.start, numbers[mark.start]) for mark, note in zip(marks, texts, strict=True))
    edits: list[Edit] = []
    lonely = {c.start: c for c in every if c.name == "footnotetext"}
    for call in every:
        if call.name in ("footnote", "tablefootnote"):
            edits.append((call.start, call.args[1].start, "\\footnote"))
        elif call.name == "footnotemark":
            same = [c for c in every if c.name != "footnotemark" and numbers[c.start] == numbers[call.start]]
            own = [c for c in same if c.name == "footnotetext"] or same  # or a second mark of a \footnote: Word shows it again
            note = next((c for c in own if c.start > call.start), own[-1] if own else None)
            if note is None:
                paper.issue(call.start, "command_skipped", token="\\footnotemark")
            else:
                edits += [(call.start, call.end, "\\footnote{" + note.args[1].text + "}")]
                lonely.pop(note.start, None)
                edits += [(note.start, note.end, "")] if note.name == "footnotetext" else []
    for call in lonely.values():  # a note without a mark: Word gives it one
        paper.issue(call.start, "command_skipped", token="\\footnotetext")
        edits.append((call.start, call.args[1].start, "\\footnote"))
    paper.edit(edits)


_OUTSIDE, _MATH, _MATH_TEXT = range(3)  # text, a formula, and text in a formula


def _modes(text: str, boxes: Iterable[Argument] = (), formulas: Iterable[tuple[int, int]] = ()) -> bytearray:
    """For each character what it stands in. ``boxes``: arguments in which a formula is text again, as in ``\\text``;
    ``formulas``: further ones."""
    words = [(call.args[0].start, call.args[0].end) for call in calls(text, _TEXT)] + [(box.start, box.end) for box in boxes]
    spans = [(start, end, _MATH) for _, start, end, _ in math_spans(text)] + [(start, end, _MATH_TEXT) for start, end in words]
    spans += [(start, end, _MATH) for start, end in formulas]
    out = bytearray(len(text) + 1)
    for start, end, mode in sorted(spans):  # an inner one after the one around it
        if mode == _MATH or out[start] != _OUTSIDE:
            out[start:end] = bytes([mode]) * (end - start)
    return out


def _boxes(paper: Paper) -> None:
    r"""A box becomes its content: ``{..}`` in the text, ``\text{..}`` in a formula."""
    text = paper.text
    edits: list[Edit] = []
    for call in calls(text, {"IEEEPARstart": "mm", "texorpdfstring": "mm"}):
        edits.append((call.start, call.end, call.args[0].text + (call.args[1].text if call.name == "IEEEPARstart" else "")))
    edits += [(call.start, call.args[0].start, "\\textsuperscript") for call in calls(text, {"tnote": "m"})]
    in_table = environments(text, TABLES)
    for call in calls(text, {"parbox": "ooomm"}):
        content = call.args[-1]
        if "\\caption" in content.text or any(e.holds(call.start) for e in in_table):
            edits += [(call.start, content.start + 1, "\\begin{minipage}{0pt}"), (content.end - 1, call.end, "\\end{minipage}")]
    paper.edit(edits)
    for name, code in {"colorbox": "command_skipped", "fcolorbox": "command_skipped", "textcolor": "colour_lost"}.items():  # once for the paper
        for at, _ in itertools.islice(commands(paper.text, {name}), 1):
            paper.issue(at, code, token="\\" + name)
    paper.edit((call.start, call.args[-1].start, "") for call in calls(paper.text, {"textcolor": "omm"}) if "\\caption" in call.args[-1].text)
    while boxes := list(calls(paper.text, _BOXES)):  # the outer ones first: they decide what an inner one stands in
        modes = _modes(paper.text, [call.args[-1] for call in boxes])
        paper.edit([_unboxed(call, modes[call.start]) for call in boxes])


def _unboxed(call: Call, mode: int) -> Edit:
    content = call.args[-1]
    if mode == _MATH:
        return call.start, call.end, in_formula(content.text)
    return call.start, content.start, "\\/" if mode == _OUTSIDE else ""


def _subfloat_commands(paper: Paper) -> None:
    r"""``\subfloat[..]{..}`` and its kin, and a ``minipage`` with a ``\subcaption``, as the environments ``subfigure`` and ``subtable``."""
    text = paper.text
    floats = environments(text, _FLOATS)
    boxes = environments(text, _SUBFLOATS | {"minipage"})
    subfloats = [b for b in boxes if b.name in _SUBFLOATS]
    found = list(calls(text, _SUBFLOAT_COMMANDS))
    titled = [c.start for c in found if (c.args[0] is None if c.name == "subcaptionbox" else any(c.args[:-1]))]
    titled += [c.start for c in calls(text, _CAPTIONS) if c.args[0] is None and (c.name == "subcaption" or any(b.holds(c.start) for b in subfloats))]
    last: dict[int, int] = {}  # float -> its last titled part
    for at in titled:
        if (parent := next((e for e in reversed(floats) if e.holds(at)), None)) is not None:
            last[parent.start] = max(last.get(parent.start, -1), at)
    edits: list[Edit] = []
    for call in found:
        parent = next((e for e in reversed(floats) if e.holds(call.start)), None)
        if parent is None:
            continue
        *before, content = call.args
        paper.subfig |= call.name == "subfloat"
        caption = before[2] if call.name == "subcaptionbox" else next((x for x in reversed(before) if x), None)
        star = "*" if (call.name == "subcaptionbox" and before[0]) or (caption is None and call.start > last.get(parent.start, -1)) else ""
        kind = "subtable" if call.name == "subtable" or _FLOATS[parent.name] == "table" else "subfigure"
        edits.append((call.start, content.start + 1, f"\\begin{{{kind}}}{{0pt}}"))
        edits.append((content.end - 1, call.end, f"\\caption{star}{{{caption.text if caption else ''}}}\\end{{{kind}}}"))
    for env in boxes:
        alone = env.name == "minipage" and not any(box.holds(env.start) or env.holds(box.start) for box in boxes)
        parent = next((e for e in reversed(floats) if alone and e.holds(env.start)), None)
        given = read_arguments(text, env.body_start, "ooom")
        if parent and given and next(commands(text, {"subcaption"}, env.body_start, env.body_end), None):
            kind = "sub" + _FLOATS[parent.name]
            edits += [(env.start, given[1], f"\\begin{{{kind}}}{{0pt}}"), (env.body_end, env.end, f"\\end{{{kind}}}")]
    paper.edit(edits)


# ---- lists

_COUNTER_STYLE = r"\\(arabic|roman|Roman|alph|Alph|chinese)"
_WORD_LABEL = re.compile(rf"(\(?){_COUNTER_STYLE}\*([.)])")
_SHORT_LABEL = re.compile(r"\{[^{}]*\}|(?<![A-Za-z])[AaIi](?![A-Za-z])|1")  # [(i)], [Step 1:], but not [nosep]
_LEVELS = ("arabic", "alph", "roman", "Alph")


def _lists(paper: Paper) -> None:
    text, edits = paper.text, []
    lists = environments(text, _LISTS)
    items: dict[int, list[Call]] = {env.start: [] for env in lists}
    for call in calls(text, {"item": "o"}):
        around = [env for env in lists if env.holds(call.start)]
        if around:
            end = skip_space(text, call.end, newlines=False) if call.args[0] else call.end
            items[around[-1].start].append(Call(call.start, "item", call.args, end))
    numbered = _Enumerations(paper, lists, items)
    for env in lists:
        options = read_arguments(text, env.body_start, "o")
        assert options is not None
        kind, inline = env.name.removesuffix("*"), env.name.endswith("*")
        if kind == "enumerate":
            edits += numbered.rewrite(env, options[0][0], options[1])
        elif kind == "tablenotes":
            edits += [(i.start, i.end, "\\par " + (f"\\textsuperscript{{{i.args[0].text}}} " if i.args[0] else "")) for i in items[env.start]]
        else:
            edits.append((env.start, options[1], "") if inline else (env.body_start, options[1], ""))
            for item in items[env.start]:
                label = item.args[0].text.strip() if item.args[0] else None
                if kind == "description" and label is None and not inline:  # pandoc wants a label
                    edits.append((item.start, item.end, "\\item[] "))
                elif inline:
                    edits.append((item.start, item.end, ("" if kind == "description" else "• ") if label is None else label + " "))
                elif label is not None and kind == "itemize":
                    plain = not label or label.strip("{}").replace(" ", "") in _BULLETS
                    edits.append((item.start + 5, item.end, "{}" if plain else " {" + label + "} "))
        if inline:
            edits.append((env.body_end, env.end, ""))
    edits += [(at, at + 1, "") for at, _ in numbered.definitions]
    paper.edit(edits)


class _Enumerations:
    """``enumerate``: the labels Word can count itself stay; others become text. ``\\ref`` prints what LaTeX does."""

    def __init__(self, paper: Paper, lists: list[Env], items: dict[int, list[Call]]) -> None:
        self.paper, self.items = paper, items
        self.lists = [env for env in lists if env.name == "enumerate" or env.name == "enumerate*"]
        own = _THEOREMS | _theorem_kinds(paper.text)[0].keys()
        self.inner = environments(paper.text, _LISTS | _NUMBERED_MATH | _SUBFLOATS | {n + "*" for n in _NUMBERED_MATH} | own | _FLOATS.keys() | LONGTABLES)
        self.labels = _labels(paper.text)
        self.definitions = [(at, d) for at, d in paper.definitions() if re.fullmatch(r"(?:the|label)enum(i{1,3}v?)", d.name)]
        self.starts = [c for c in calls(paper.text, {"setcounter": "mm"}) if re.fullmatch(r"enumi{1,3}v?", c.args[0].text) and _whole(c) is not None]
        self.references: dict[int, list[tuple[int, str, str]]] = {}  # list -> for each item what \ref prints, and its label
        self.last: dict[str, int] = {}  # level or series -> the last number, for resume
        self.styles: dict[str, tuple[str, str]] = {}  # the same -> label and reference, for resume*

    def formats(self, env: Env, level: int, options: dict[str, str]) -> tuple[str, str]:
        """The label and what a reference prints, with ``\\arabic*`` or another style for the number."""
        counter = "enum" + ("i", "ii", "iii", "iv")[min(level, 4) - 1]
        first = next((item.start for item in self.items[env.start]), env.body_end)
        held: dict[str, list[str]] = {}
        for _, d in itertools.takewhile(lambda found: found[0] < first, self.definitions):
            bodies = held.setdefault(d.name, [])
            held[d.name] = bodies[: len(bodies) - d.ended] if d.ended else [*bodies, d.body]
        now = {name: bodies[-1] for name, bodies in held.items() if bodies}
        number = "\\" + _LEVELS[min(level, 4) - 1] + "*"
        the = re.sub(r"\{" + counter + r"\}", "*", now.get("the" + counter, number))
        label = now.get("label" + counter, "(\\the" + counter + ")" if level == 2 else "\\the" + counter + ".")
        label = re.sub(r"\\the" + counter + r"(?![A-Za-z])", lambda _: the, re.sub(r"\{" + counter + r"\}", "*", label))
        outer = [e for e in self.lists if e.holds(env.start)]
        items = self.references.get(outer[-1].start, []) if outer else []
        above, printed = next(((shown, label) for at, shown, label in reversed(items) if at < env.start), ("", ""))
        reference = (above if level < 3 else re.sub(r"([a-z]+)$", r"(\1)", above) if level == 3 else above) + the
        own = printed + options["label*"] if "label*" in options else options.get("label")
        short = next(iter(options), "")
        if own is None and not options.get(short):
            styles = {"A": "Alph", "a": "alph", "I": "Roman", "i": "roman", "1": "arabic"}
            found = next((m for m in _SHORT_LABEL.finditer(short) if m[0] in styles), None)
            own = None if found is None else short[: found.start()] + "\\" + styles[found[0]] + "*" + short[found.end() :]
        if own is not None:
            label = reference = re.sub(r"\{" + counter + r"\}", "*", own)
        return label, options.get("ref", reference)

    def rewrite(self, env: Env, given: Argument | None, begin_end: int) -> list[Edit]:
        items, options = self.items[env.start], _options(given.text if given else "")
        level = 1 + sum(e.holds(env.start) for e in self.lists)
        label, reference = self.formats(env, level, options)
        series = options.get("resume") or options.get("resume*") or str(level)
        label, reference = self.styles.get(series, (label, reference)) if "resume*" in options else (label, reference)
        first = items[0].start if items else env.body_end
        counter = next((c for c in self.starts if env.body_start <= c.start < first), None)
        start = _whole(counter) + 1 if counter else int(options["start"]) if options.get("start", "").isdecimal() else 1  # type: ignore[operator]
        start = self.last.get(series, 0) + 1 if "resume" in options or "resume*" in options else start
        edits: list[Edit] = [(counter.start, counter.end, "")] if counter else []

        own = [item.args[0].text.strip() if item.args[0] else None for item in items]
        style = _WORD_LABEL.fullmatch(label)
        inline = env.name.endswith("*")
        as_text = inline or style is None or style[2] == "chinese" or (bool(items) and None not in own)
        begin = ""
        if not as_text:
            sample = style[1] + {"arabic": "1", "roman": "i", "Roman": "I", "alph": "a", "Alph": "A"}[style[2]] + style[3]
            begin = "" if label == "\\arabic*." or (level == 2 and label == "(\\alph*)") else f"[{sample}]"
            begin += f"\\setcounter{{enum{('i', 'ii', 'iii', 'iv')[min(level, 4) - 1]}}}{{{start - 1}}}" if start != 1 else ""
        elif not inline:
            edits += _renamed(self.paper.text, env, "itemize")
        shown = self.references[env.start] = []
        number, counted, referred = start - 1, False, ""
        for n, item in enumerate(items):
            if own[n] is None:
                number += 1
                printed, referred = (re.sub(_COUNTER_STYLE + r"\*", lambda m, n=number: _counted(m[1], n), x) for x in (label, reference))
            else:
                printed = own[n]
                referred = referred if counted else printed  # LaTeX prints the last one it counted
            if inline:
                edits.append((item.start, item.end, printed + " "))
            elif as_text:
                edits.append((item.start + 5, item.end, " {" + printed + "} "))
            elif own[n] is not None:  # LaTeX does not count it: a paragraph of the item before
                edits.append((item.start, item.end, "\\par {" + printed + "} " if printed else "\\par "))
            elif n and not counted:
                edits.append((item.start, item.start, "\\begin{enumerate}" + begin))
            counted = counted or own[n] is None
            shown.append((item.start, referred, printed))
            stop = items[n + 1].start if n + 1 < len(items) else env.body_end
            inner = [e for e in self.inner if item.end <= e.start < stop]
            labels = [x for x in self.labels if item.end <= x.start and x.end <= stop and not any(e.holds(x.start) for e in inner)]
            self.paper.register(labels, _Target("item", referred, own[n] or ""))
        moved = not as_text and bool(own) and own[0] is not None
        edits.append((env.start, begin_end, "") if inline or moved else (env.body_start, begin_end, begin))
        for key in {series, str(level), options.get("series", series)}:
            self.last[key], self.styles[key] = number, (label, reference)
        return edits


def _renamed(text: str, env: Env, name: str) -> list[Edit]:
    begin, end = text.rfind("{", 0, env.body_start), text.rfind("{", 0, env.end)
    return [(begin + 1, env.body_start - 1, name), (end + 1, env.end - 1, name)]


# ---- floats


def _own_caption(text: str, envs: list[Env], box: Env) -> bool:
    parts = [e for e in envs if e.name in _SUBFLOATS]
    return any(not any(e.holds(at) for e in parts) for at, _ in commands(text, {"caption"}, box.body_start, box.body_end))


def _groups(text: str) -> list[Env]:
    r"""The groups in braces; the text of a ``\textbf`` or the like has that name, for it is no box."""
    open_: list[int] = []
    out: list[Env] = []
    for found in re.finditer(r"\\.|[{}]", text, re.S):
        if found[0] == "{":
            open_.append(found.start())
        elif found[0] == "}" and open_:
            word = re.search(r"\\([A-Za-z]+)\s*$", text[max(0, open_[-1] - 40) : open_[-1]])
            out.append(Env(word[1] if word is not None and word[1] in _TAKES else "{", open_[-1], open_[-1] + 1, *found.span()))
            open_.pop()
    return out


def _kinds_at(text: str, kinds: list[tuple[int, str]], places: Iterable[int]) -> dict[int, dict[str, int]]:
    """For each of ``places``, where each kind was set last by one of ``kinds`` whose group still holds there."""
    events = [(at, 0, kind) for at, kind in kinds] + [(at, 1, "") for at in places] + [(found.start(), 2, found[0]) for found in re.finditer(r"\\.|[{}]", text, re.S)]
    groups: list[dict[str, int]] = [{}]
    out: dict[int, dict[str, int]] = {}
    for at, step, what in sorted(events):
        if step == 0:
            groups[-1][what] = at
        elif step == 1:
            out[at] = dict(groups[-1])
        elif what == "{":
            groups.append(dict(groups[-1]))
        elif what == "}" and len(groups) > 1:
            groups.pop()
    return out


def _left_of(box: Env) -> str:
    """What stays where the content of ``box`` was: a group may be the argument of a command."""
    return "{}" if box.name == "{" and box.start < box.body_start else ""


def _captionof(paper: Paper) -> None:
    r"""``\captionof{table}{..}``: the box around it becomes the float it stands for. One in a float of the other
    kind moves out of it."""
    text, edits = paper.text, []
    envs = environments(text)
    boxed = [(call.start, call.end) for call in calls(text, _SUBFLOAT_COMMANDS)]
    parts = [*boxed, *((e.start, e.end) for e in envs if e.name in _SUBFLOATS)]
    setups = list(calls(text, {"captionsetup": "m"}))  # each holds a kind only
    titles = list(calls(text, {"captionof": "*mom"}))
    held = _kinds_at(text, [*((c.end, c.args[0].text) for c in setups), *((c.end, c.args[1].text.strip()) for c in titles)], (at for at, _ in parts))
    groups = _groups(text)

    def behind(e: Env, name: str, place: int) -> int:
        """Where the last part in ``e`` ends that belongs to the float around, for no caption before it set the kind; or 0."""
        return max((end for at, end in parts if e.start < at < place and held[at].get(name, -1) <= e.start), default=0)

    boxes: dict[tuple[int, int], tuple[str, Env, Env | None, list[Edit]]] = {}  # a box -> its kind, the float around it, its captions
    bare: list[tuple[str, int, Env]] = []  # those that stay in a float: kind, place, float
    for call in titles:
        star, (_, kind, _, caption) = "*" if call.args[0] else "", call.args
        name = kind.text.strip()
        around = [e for e in reversed(envs) if e.holds(call.start)]
        inside = any(e.name in TABLES | _SUBFLOATS | _ALGORITHMS for e in around) or any(a < call.start < b for a, b in boxed)
        if name not in ("figure", "table") or inside:
            continue
        outer = next((e for e in around if e.name in _FLOATS), None)
        pictures, tabulars = r"\\includegraphics|\\begin\s*\{verbatim\}", r"\\begin\s*\{(?:tabular|longtable)"
        ours, theirs = (tabulars, pictures) if name == "table" else (pictures, tabulars)
        inner = around[: around.index(outer) if outer else None]
        if outer is not None:  # a group is a box too
            inner = sorted([*inner, *(e for e in groups if e.name == "{" and outer.start < e.start and e.holds(call.start))], key=lambda e: -e.start)
            for n, e in enumerate(inner):
                if past := behind(e, name, call.start):  # what follows that part can move, unless the caption stands for the part
                    past = max([past, *(x.end for x in [*envs, *groups] if e.start < x.start < past < x.end)])
                    known = re.search(ours, text[past : e.body_end]) or re.search(ours, text[e.body_start : past]) is None
                    inner[n:] = [Env("{", past, past, e.body_end, e.body_end)] if known else []
                    break
        inner = [e for e in inner if e.name in _CAPTIONED_BOXES or e.name == "{"]
        box = next(iter(inner), None)
        if outer is not None:  # the smallest box with what the caption stands for, and the minipage around it when nothing else there is the float's
            free = [e for e in inner if not _own_caption(text, envs, e)]
            box = next((e for e in free if re.search(ours, text[e.body_start : e.body_end])), free[0] if free else outer)
            for e in free:
                beside = re.sub(r"\\captionsetup\{\w+\}", "", text[e.body_start : box.start] + text[box.end : e.body_end]) if e.start < box.start else "-"
                if not beside.strip() or (e.start < box.start and e.name == "minipage" != box.name and re.search(theirs, beside) is None):
                    box = e
        if box is None:
            end = next((label.end for label in _label_after(text, call.end)), call.end)
            edits.append((call.start, end, f"\\begin{{{name}}}\\caption{star}{text[caption.start : end]}\\end{{{name}}}"))
        elif outer is not None and _FLOATS[outer.name] == name:
            edits.append((call.start, kind.end, "\\caption" + star))
        elif box is outer:
            bare.append((name, call.start, outer))  # type: ignore[arg-type]
        else:
            captions = boxes.setdefault((box.start, box.end), (name, box, outer, []))
            if captions[0] == name:  # one of the other kind stays what it is
                captions[3].append((call.start, kind.end, "\\caption" + star))
    moving: list[tuple[str, Env, Env | None, list[Edit]]] = []
    for new in sorted(boxes.values(), key=lambda b: (b[1].start, -b[1].end)):
        around_it = next((b for b in moving if b[0] == new[0] and b[2] is new[2] and new[1].end <= b[1].end), None)
        if around_it is None:
            moving.append(new)
        else:  # it goes with the box around it, which _split_floats divides
            around_it[3].extend(new[3])
    for name, box, outer, captions in moving:
        width = read_arguments(text, box.body_start, _CAPTIONED_BOXES.get(box.name, ""))
        inside = paper.source.part(box.start, box.end)
        inside.edit((a - box.start, b - box.start, new) for a, b, new in [
            (box.start, width[1] if width else box.body_start, f"\\begin{{{name}}}"), *captions, (box.body_end, box.end, f"\\end{{{name}}}"),
            *((c.start, c.end, "") for c in setups if box.start <= c.start < box.end),
        ])  # fmt: skip
        if outer is None:
            edits.append((box.start, box.end, inside))
        else:
            stay = [place for kind, place, owner in bare if kind == name and owner is outer]  # the numbers go by the order
            if stay and stay[0] < box.start < stay[-1]:  # it stays between them; pandoc reads no caption in a box
                around = [e for e in [*envs, box] if e.name in _CAPTIONED_BOXES.keys() - {"minipage"} | {"{"} and box.start <= e.start < box.end]
                edits += [edit for e in around for edit in ((e.start, e.body_start, _left_of(e) + "\\par "), (e.body_end, e.end, "\\par "))]
                continue
            left = text[outer.body_start : box.start]
            for _, other, owner, _ in moving:
                left = left.replace(text[other.start : other.end], "") if owner is outer else left
            first = re.search(r"\\(?:sub)?caption(?!setup)|\\includegraphics|\\subfloat|\\begin\s*\{subfigure", left) is None
            at = outer.start if (stay[0] > box.start if stay else first) else outer.end
            edits += [(box.start, box.end, _left_of(box)), (at, at, inside)]
    paper.edit([*edits, *((c.start, c.end, "") for c in setups)])


def _environments(paper: Paper) -> None:
    text = paper.text
    envs = environments(text)
    floats = [e for e in envs if e.name in _FLOATS]
    titles = list(calls(text, _CAPTIONS | {"captionof": "*mom"})) if floats else []
    edits: list[Edit] = []
    for env in envs:
        shape, begin, end = _WRAPPERS.get(env.name), "", ""
        in_float = env.name in _FLOAT_BOXES and any(e.holds(env.start) for e in floats)
        if in_float and not any(c.start < env.start < c.end for c in titles):
            continue  # _split_floats
        if env.name in _FLOATS:
            edits += _renamed(text, env, _FLOATS[env.name])
            if env.name.startswith("wrap") and (found := read_arguments(text, env.body_start, "omom")) is not None:
                edits.append((env.body_start, found[1], ""))
        elif env.name in ("threeparttable", "tablenotes"):
            end = "\\par "
        elif env.name == "minipage":
            shape, begin, end = "ooom", "" if in_float else "\\par ", "\\par "
        elif env.name in _SUBFLOATS and (found := read_arguments(text, env.body_start, "ooom")) is not None:
            edits.append((env.body_start, found[1], "{0pt}" if env.name.startswith("subfigure") else ""))
            if env.name.startswith("subfigure"):  # a space between two of them would be a column of its own
                edits.append((env.end, _SPACE.match(text, env.end).end(), ""))
        if shape is not None and (found := read_arguments(text, env.body_start, shape)) is not None:
            edits += [(env.start, found[1], begin), (env.body_end, env.end, end)]
    paper.edit(edits)


def _caption_owner(envs: list[Env], offset: int) -> Env | None:
    return next((e for e in reversed(envs) if e.holds(offset) and (e.name in _FLOATS or e.name in _SUBFLOATS | LONGTABLES)), None)


def _captions(paper: Paper) -> None:
    text = paper.text
    envs = environments(text)
    numbers = _Numbers(paper)
    edits: list[Edit] = []
    main: dict[int, _Target] = {}  # float or longtable -> its number
    captions: list[tuple[Call, Env]] = []
    subs: list[tuple[Call, Env]] = []
    parts = {e.start: [p.start for p in envs if p.name.startswith("subtable") and e.holds(p.start)] for e in envs if e.name == "table"}
    # a longtable takes a number where it starts, with a caption or without
    events: list[tuple[int, Call | Env]] = [(env.start, env) for env in envs if env.name == "longtable"]
    shapes = _CAPTIONS | {"captionof": "*mom"}  # one that has no box of its own
    events += [(call.start, call) for call in calls(text, shapes)]
    owners = [(call, _caption_owner(envs, offset)) for offset, call in events if isinstance(call, Call)]
    for env in envs:  # LaTeX counts a float without a number of its own when its parts have captions
        inside = [(call, owner) for call, owner in owners if owner and env.start <= owner.start < env.end] if env.name in ("figure", "table") else []
        titles = [call for call, owner in inside if owner.name not in _SUBFLOATS and call.name != "subcaption"]
        if len(titles) < len(inside) and all(call.args[0] for call in titles):
            events.append((inside[-1][0].start, env))
            if env.name == "figure" and not titles:  # pandoc would repeat that of the last part
                edits.append((env.body_end, env.body_end, "\\caption*{}"))
    events += [(call.start, call) for call in calls(text, {"thefigure": "", "thetable": ""})]
    for offset, event in sorted(events, key=lambda e: e[0]):
        if event.name in ("thefigure", "thetable"):  # in the text, or in a \\tag; before the title of its own float it is not known
            if not any(env.holds(offset) and env.name in ("figure", "table") and env.start not in main for env in envs):
                edits.append((offset, skip_space(text, event.end, newlines=False), numbers.at(event.name.removeprefix("the"), offset)))
            continue
        if isinstance(event, Env):
            kind = _FLOATS.get(event.name, "table")
            main[event.start] = _Target(kind, numbers.step(kind, offset), "")
            continue
        owner, kind = _caption_owner(envs, offset), event.args[1].text.strip() if event.name == "captionof" else ""
        if owner is None or (kind and (kind not in ("figure", "table") or owner.name not in _FLOATS)):
            continue
        star, title = event.args[0], event.args[-1]
        kind = kind or _FLOATS.get(owner.name, "table")
        edits += [(title.start + a, title.start + b, new) for a, b, new in _one_paragraph(title.text)]
        if owner.name in _SUBFLOATS or event.name == "subcaption":
            subs.append((event, owner))
            continue
        long, again = owner.name in LONGTABLES, any(o.start == owner.start for _, o in captions)
        prefix = ""
        if star is None and owner.name != "longtable*":
            target = _Target(kind, main[owner.start].number if long else numbers.step(kind, offset), (event.args[-2] or title).text)
            main[owner.start] = target if long else main.get(owner.start, target)
            paper.counts[kind + "s"] += not (long and again)
            paper.register(_labels(text, title.start, title.end) + _label_after(text, title.end), target)
            prefix = t(f"papers.word.caption.{kind}", paper.language, n=target.number)
        if parts.get(owner.start):  # pandoc would give it to one of the parts: it stands above or below all of them
            words, end = paper.source.part(title.start, title.end), (_label_after(text, title.end) or [title])[0].end
            words.edit(_one_paragraph(title.text))
            at = owner.start if offset < parts[owner.start][0] else owner.end
            edits += [(offset, end, ""), (at, at, "\\begin{orangecaption}" + prefix + words.text + text[title.end : end] + "\\end{orangecaption}")]
            continue
        captions.append((event, owner))
        if long and again:  # pandoc knows one title: a further one is a row
            spec = read_arguments(text, owner.body_start, "om")
            edits.append((offset, title.start + 1, f"\\multicolumn{{{column_count(spec[0][1].text) if spec else 1}}}{{c}}{{" + prefix))
        else:
            edits += [(offset, title.start, "\\caption" + ("*" if star and not long else "")), (title.start + 1, title.start + 1, prefix)]
    edits += _sub_captions(paper, envs, subs, main)
    for env in envs:
        if env.name.startswith("subtable"):
            edits += [(env.start, env.body_start, ""), (env.body_end, env.end, "\\par ")]
        if env.name == "longtable*":
            edits += _renamed(text, env, "longtable")
        if env.start in main:
            paper.register([x for x in _labels(text, env.body_start, env.body_end) if _key(x) not in paper.targets], main[env.start])
    paper.edit(edits + _split_floats(text, envs, captions))


def _one_paragraph(title: str) -> list[Edit]:
    """A paragraph end in a caption stops pandoc: it becomes a line break, or nothing at an end of the caption."""
    edits: list[Edit] = []
    space = r"(?:\\ |\s)*"
    for found in re.finditer(rf"\\\\|{space}(?:(?:\n[ \t]*\n|\\par(?![A-Za-z])){space})+", title):
        if found[0] == "\\\\":  # "par" may follow it
            continue
        inside = title[: found.start()].strip() and title[found.end() :].strip()
        edits.append((found.start() + 1, found.end() + 1, "\\newline " if inside else ""))
    return edits


def _sub_captions(paper: Paper, envs: list[Env], subs: list[tuple[Call, Env]], main: dict[int, _Target]) -> list[Edit]:
    edits: list[Edit] = []
    count: dict[int, int] = {}
    for call, owner in subs:
        parent = next((e for e in envs if e.name in _FLOATS and e.start <= owner.start and owner.end <= e.end), None)
        if parent is None:
            continue
        numbered, title = call.args[0] is None, call.args[2]
        count[parent.start] = count.get(parent.start, 0) + numbered
        letter = _counted("alph", count[parent.start])
        mark = f"({letter}) " if numbered else ""
        if parent is owner or owner.name.startswith("subtable"):
            edits += [(call.start, title.start + 1, f"\\par {mark}"), (title.end - 1, title.end, "\\par ")]
        else:
            edits += [(call.start, title.start, "\\caption"), (title.start + 1, title.start + 1, mark)]
        if parent.start in main and numbered:
            around = title if parent is owner else owner
            labels = _label_after(paper.text, title.end) + _labels(paper.text, around.start, around.end)
            paper.register(labels, _Target(main[parent.start].kind, main[parent.start].number + letter, title.text, part=letter))
    return edits


def _cut(text: str, boxes: list[Env], left: Call | Env, right: Call | Env, *, before: bool = False) -> list[int]:
    """Where a float can be cut between ``left`` and ``right``: behind the boxes that hold only the left one (``before``: before those of the right one)."""
    if before:
        at = min([right.start, *(e.start for e in boxes if e.holds(right.start) and not e.holds(left.start))])
    else:
        at = max([left.end, *(e.end for e in boxes if e.holds(left.start) and not e.holds(right.start))])
        at = next((label.end for label in _label_after(text, at)), at)
    return [at] if all(e.name in _CAPTIONED_BOXES or e.name in _FLOAT_BOXES or e.name == "{" for e in boxes if e.holds(at)) else []


def _split_floats(text: str, envs: list[Env], captions: list[tuple[Call, Env]]) -> list[Edit]:
    """pandoc keeps one caption and one table of a float: a float with more becomes several, each of the kind of its caption. The ``_FLOAT_BOXES`` go."""
    edits: list[Edit] = []
    groups = _groups(text)
    for env in envs:
        if env.name in _FLOAT_BOXES and (found := read_arguments(text, env.body_start, _FLOAT_BOXES[env.name])) is not None:
            edits += [(env.start, found[1], ""), (env.body_end, env.end, "\\par ")]
    for env in envs:
        own = [call for call, owner in captions if owner is env]
        if not own or env.name not in _FLOATS:
            continue
        inside = [e for e in envs if env.holds(e.start)]
        boxes = [*inside, *(e for e in groups if env.holds(e.start))]
        tabulars = [e for e in inside if e.name in TABLES and not any(o.name in TABLES and o.holds(e.start) for o in inside)]
        if len(own) < 2 and len(tabulars) < 2:
            continue
        pictures = (at for at, _ in commands(text, {"includegraphics"}, env.body_start, env.body_end))
        content = sorted([*pictures, *(e.start for e in inside if e.name not in _CAPTIONED_BOXES and e.name not in _FLOAT_BOXES)])
        full = [e for e in boxes if bisect_right(content, e.start) < bisect_left(content, e.body_end)]
        above = own[0].start < min(content, default=env.end)  # its titles stand above what they are for
        cuts = [(env.body_start, env.name)]
        for first, second in itertools.pairwise(own):
            kind = second.args[1].text.strip() if second.name == "captionof" else env.name
            alone = [any(e.holds(a.start) and not e.holds(b.start) for e in full) for a, b in ((first, second), (second, first))]
            below = bisect_left(content, cuts[-1][0]) < bisect_left(content, first.start)  # but not this one
            before = above and not below and (alone[1] or not alone[0])  # a box with its title and its picture is whole
            cuts += [(at, kind) for at in _cut(text, boxes, first, second, before=before)]
        for (start, kind), end in zip(cuts[:], [*(at for at, _ in cuts[1:]), env.body_end], strict=True):
            here, title = [e for e in tabulars if start <= e.start < end], next((call for call in own if start <= call.start < end), None)
            if kind == "table" and len(here) > 1 and title is not None:  # the caption stays with the table in its box, or the one it stands over
                box = next((e for e in sorted(full, key=lambda e: -e.start) if e.holds(title.start) and any(e.holds(o.start) for o in here)), env)
                near = [e for e in here if box.holds(e.start)]
                mate = next((e for e in near if e.start > title.start), near[-1])
                n, (first, last) = here.index(mate), sorted((mate, title), key=lambda e: e.start)
                cuts += [(at, kind) for at in (_cut(text, boxes, here[n - 1], first) if n else [])]
                cuts += [(at, kind) for at in (_cut(text, boxes, last, here[n + 1]) if n + 1 < len(here) else [])]
        cuts.sort()
        for (_, now), (at, kind) in itertools.pairwise(cuts):
            held = [e.name for e in sorted(boxes, key=lambda e: e.start) if e.holds(at) and e.name not in _FLOAT_BOXES]
            around = [("{", "}") if name == "{" else (f"\\begin{{{name}}}", f"\\end{{{name}}}") for name in held]
            new = "".join(end for _, end in reversed(around)) + f"\\end{{{now}}}\n\\begin{{{kind}}}" + "".join(begin for begin, _ in around)
            space = _SPACE_BEFORE.search(text, max(0, at - 200), at)  # beside a picture it would halve it
            edits.append((space.start() if space else at, _SPACE.match(text, at).end(), new))  # type: ignore[union-attr]
        if cuts[-1][1] != env.name:
            edits.append((env.body_end, env.end, f"\\end{{{cuts[-1][1]}}}"))
    return edits


def _empty_floats(paper: Paper) -> None:
    """A float without a picture or table is its caption: Word would get a table without rows."""
    text, edits = paper.text, []
    envs = environments(text)
    for env in envs:
        body = text[env.body_start : env.body_end]
        if env.name not in ("figure", "table") or re.search(r"\\begin\s*\{(?:tabular|longtable)", body):
            continue
        if "\\includegraphics" in body:  # pandoc drops the caption of a table without a table; its number is in it
            edits += _renamed(text, env, "figure") if env.name == "table" else []
            continue
        if not body.strip():
            edits.append((env.start, env.end, ""))
            continue
        own = [call for call in calls(text, _CAPTIONS) if (owner := _caption_owner(envs, call.start)) is not None and owner.start == env.start]
        placement = read_arguments(text, env.body_start, "o")
        if own and placement:
            edits += [(env.start, placement[1], "\\par "), *((call.start, call.end, "") for call in own)]
            edits.append((env.body_end, env.end, "".join(f"\\par {call.args[2].text}" for call in own) + "\\par "))
    paper.edit(edits)


# ---- spaces, symbols, formulas


def _spaces(paper: Paper) -> None:
    """pandoc drops ``\\quad`` and the like outside of formulas, which joins the words around them."""
    text, edits = paper.text, []
    math, in_table = math_mask(text), environments(text, TABLES)
    for at, _ in commands(text, {"\\"}):  # a line break before a blank line: the paragraph ends anyway
        end = row_end(text, at + 2)
        if not math[at] and re.compile(r"[ \t]*\n[ \t]*\n").match(text, end) and not any(e.holds(at) for e in in_table):
            edits.append((at, end, ""))
    for call in calls(text, _SPACES | dict.fromkeys(_THIN_SPACES, "") | {"hskip": ""}):
        if call.name in _THIN_SPACES:
            edits += [] if math[call.start] else [(call.start, call.end, _THIN_SPACES[call.name])]
            continue
        end, positive = call.end, True
        length, stretch = call.args[1].text if call.name == "hspace" else "", ""
        if call.name == "hskip":
            found = _HSKIP.match(text, end)
            if found is None:
                continue
            length, stretch, end = found["amount"], found["stretch"], found.end()
        elif text.startswith("{}", end):
            end += 2
        if length:
            amount = re.match(r"\s*\+?\s*(\d*\.?\d+)", length)
            positive = "plus" in length + stretch or not (length.lstrip().startswith("-") or (amount and float(amount[1]) == 0))
        if math[call.start]:
            continue
        end = skip_space(text, end, newlines=False) if positive else end
        edits.append((call.start, end, "{}" if not positive else "\u2003" if call.name in ("quad", "qquad") else "\\ "))
    paper.edit(edits)


def _symbols(paper: Paper) -> None:
    text, edits = paper.text, []
    modes = _modes(text)
    for call in calls(text, dict.fromkeys(_SYMBOLS, "") | {"ding": "m"}):
        symbol = _DINGS.get(_key(call)) if call.name == "ding" else _SYMBOLS[call.name]
        if symbol is not None and modes[call.start] != _MATH:
            edits.append((call.start, call.end if call.name in ("ding", "pm") else skip_space(text, call.end, newlines=False), symbol))
    edits += [(at, at + len("\\path"), "\\nolinkurl") for at, _ in commands(text, {"path"})]
    # a box like \\mbox, but known only now: before the tables are read, a column of formulas is not one yet
    edits += [(call.start, call.args[0].start, "\\/") for call in calls(text, {"text": "m"}) if modes[call.start] == _OUTSIDE]
    for at, name in commands(text, _ACCENTS):  # \\'{\\i}: one letter, not an accent behind a letter without its dot
        if (dotless := _DOTLESS.match(text, at + 1 + len(name))) is not None:
            edits.append((at + 1 + len(name), dotless.end(), "{" + (dotless[1] or dotless[2]) + "}"))
    paper.edit(edits)


def _formula_fonts(paper: Paper) -> None:
    r"""``\rm x`` as ``\mathrm{x}`` up to the end of its group or cell, and names pandoc does not know in a formula."""
    text = paper.text
    modes, math = _modes(text, [call.args[1] for call in calls(text, {"tag": "*m"})]), math_mask(text)
    edits = [edit for env in environments(text, {"dcases"}) for edit in _renamed(text, env, "cases")]
    edits += [(call.start, call.args[2].start, "") for call in calls(text, {"textcolor": "omm"}) if math[call.start]]
    for env in environments(text, {"aligned", "alignedat", "gathered", "array"}):  # [t]: how it stands beside the rest
        if (position := _POSITION.match(text, env.body_start)) is not None and (env.name == "array" or position[0][0] == "["):
            edits.append((env.body_start, position.end(), ""))
    done = 0
    for _, start, end, _ in sorted(math_spans(text)):
        if start < done:  # a formula in the text of another one
            continue
        done = end
        groups = [0]  # how many fonts were switched in each open group
        for found in re.compile(r"\\([A-Za-z]+)|\\.|[{}&]|$", re.S).finditer(text, start, end):
            name, at = found[1], found.start()
            if found[0] in ("}", "&", "\\\\", "") or name in ("end", "right"):
                edits.append((at, at, "}" * groups[-1]))
                groups[-1] = 0
            if found[0] == "{" or name in ("begin", "left"):
                groups.append(0)
            elif (found[0] == "}" or name in ("end", "right")) and len(groups) > 1:
                groups.pop()
            elif name in _SIZES or (modes[at] == _MATH_TEXT and name in _BARE):
                edits.append((at, found.end(), ""))
            elif modes[at] == _MATH_TEXT and (name in _TEXT or name in ("emph", "textsc")):  # pandoc reads only plain words there
                edits.append((at, found.end(), ""))
                paper.issue(at, "command_skipped", token="\\" + name)
            elif name in _MATH_NAMES:
                option = read_arguments(text, found.end(), "o" if name in ("smash", "cfrac") else "")
                edits.append((at, option[1], _MATH_NAMES[name]))  # type: ignore[index]
            elif name in _MATH_FONTS and modes[at] == _MATH:
                edits.append((at, found.end(), "\\" + _MATH_FONTS[name] + "{"))
                groups[-1] += 1
    paper.edit(edits)


class _Equations:
    """Each numbered row gets its number as text at its end, and an anchor before the formula."""

    def __init__(self, paper: Paper) -> None:
        self.paper = paper
        self.numbers = _Numbers(paper)
        self.edits: list[Edit] = []

    def run(self) -> None:
        text = self.paper.text
        envs = environments(text)
        found = [(e.start, e.body_start, e.body_end, e.end) for e in envs if e.name.removesuffix("*") in _NUMBERED_MATH or e.name == "displaymath"]
        found += [span for span in math_spans(text) if text.startswith(("\\[", "$$"), span[0])]
        events: list[tuple[int, Env | tuple[int, int, int, int]]] = [(e.start, e) for e in envs if e.name == "subequations"]
        events += [(span[0], span) for span in found]
        counts_here = {name for name, (_, counter) in _theorem_kinds(text)[0].items() if counter == "equation"}
        events += [(e.start, e) for e in envs if e.name in counts_here]
        current: Env | None = None
        numbers, before = self.numbers, ({}, {})  # the counters outside of the subequations
        for offset, event in sorted(events, key=lambda e: e[0]):
            if current is not None and offset >= current.end:
                numbers.at("equation", current.end - 1)
                numbers.values["equation"], numbers.formats = before
                current = None
            if isinstance(event, Env) and event.name in counts_here:
                self.paper.shared.append(numbers.step("equation", offset))
            elif isinstance(event, Env):
                number = numbers.step("equation", offset)
                before = numbers.values["equation"], numbers.formats
                numbers.values["equation"] = 0
                numbers.formats = {**numbers.formats, "parentequation": number, "equation": number + "\\alph{equation}"}
                current = event
                own = [x for x in _labels(text, event.body_start, event.body_end) if not any(a < x.start < b for a, _, _, b in found)]
                self.paper.register(own, _Target("equation", number, ""))
                self.edits += [(x.start, x.end, "") for x in own]
                self.edits += [(event.start, event.body_start, "".join(map(_anchor, own))), (event.body_end, event.end, "")]
            else:
                self.formula(*event, outside=current is None)
        self.paper.edit(self.edits)

    def formula(self, start: int, body_start: int, body_end: int, end: int, *, outside: bool) -> None:
        text = self.paper.text
        opening, body, closing = text[start:body_start], text[body_start:body_end], text[body_end:end]
        starred = opening.startswith(("\\[", "$$", "\\begin{displaymath")) or "*}" in opening
        if starred and next(commands(body, {"tag", "label", "nonumber", "notag"}), None) is None:
            return
        single = (starred and not opening.startswith("\\begin")) or opening.startswith(("\\begin{equation", "\\begin{multline", "\\begin{displaymath"))
        after = _label_after(text, end) if outside else []
        out = anchors = ""
        cursor = 0
        for words in [*calls(body, {"intertext": "m", "shortintertext": "m"}), None]:
            piece = body[cursor : words.start if words else len(body)]
            last = 0
            for a, b, mark in [*separators(piece), (len(piece), len(piece), "")]:
                if (single or mark == "&") and a < len(piece):
                    continue
                goes_on = a < len(piece) or (words is None and last > 0)  # after a last \\\\ LaTeX counts an empty row
                anchor, row = self.row(piece[last:a], body_start + cursor + last, starred, after, counted=goes_on)
                anchors, out, last = anchors + anchor, out + row + piece[a:b], b
            if words is not None:  # the formula stops for a line of text
                out = re.sub(r"\\\\\s*$", "", out) + closing + "\n\\par " + words.args[0].text + "\n" + opening
                cursor = words.end
        self.edits.append((start, end, anchors + opening + out + closing))

    def row(self, row: str, offset: int, starred: bool, after: list[Call], *, counted: bool = False) -> tuple[str, str]:
        labels = _labels(row)
        tags = list(calls(row, {"tag": "*m"}))
        silent = list(calls(row, {"nonumber": "", "notag": ""}))
        inside = itertools.takewhile(lambda e: e[0] <= offset + len(row), self.numbers.events)
        end = next((at - 1 for at, e in inside if at >= offset and isinstance(e, Definition) and e.ended), offset + len(row))  # there it is counted
        local = Source.of(row, None, self.paper.source.store)
        local.edit((x.start, x.end, "") for x in [*labels, *tags, *silent])
        row = local.text
        number = None
        if tags:  # \\tag{\\theequation}: counted by hand
            known = {"equation", "parentequation", *_SECTIONS}
            number = re.sub(r"\\the([A-Za-z]+)\s*", lambda m: self.numbers.at(m[1], end) if m[1] in known else m[0], tags[-1].args[1].text)
        elif not starred and not silent and (counted or row.strip()):
            number = self.numbers.step("equation", end)
        if number is not None:
            self.paper.counts["equations"] += 1
            self.paper.register(labels + after, _Target("equation", number, ""))
            stripped = re.sub(r"(?<!\\)((?:\\\\)*)\s+$", r"\1", row)  # `\\ ` is a space
            shown = number if tags and tags[-1].args[0] else f"({number})"
            row = stripped + "\\qquad\\text{" + shown + "}" + row[len(stripped) :]
        return "".join(map(_anchor, labels)), row


# ---- theorems, headings, references


def _theorem_kinds(text: str) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    r"""What ``\newtheorem`` defines: environment -> title and counter ("" without a number), and counter -> the one it starts again with."""
    kinds: dict[str, tuple[str, str]] = {}
    within: dict[str, str] = {}
    for call in calls(text, {"newtheorem": "*momo"}):
        star, name, shared, title, parent = call.args
        env = name.text.strip()
        counter = "" if star else kinds.get(shared.text.strip(), ("", shared.text.strip()))[1] if shared else env
        kinds[env] = title.text, counter
        if parent and counter:
            outer = parent.text.strip()
            within[counter] = kinds.get(outer, ("", outer))[1]
    return kinds, within


def _theorems(paper: Paper) -> None:
    kinds, within = _theorem_kinds(paper.text)
    paper.edit((call.start, call.end, "") for call in calls(paper.text, {"newtheorem": "*momo"}))
    for env in environments(paper.text, _THEOREMS - kinds.keys()):
        if env.name not in kinds:
            kinds[env.name] = t(f"papers.word.theorem.{env.name}", paper.language), env.name
            paper.issue(env.start, "theorem_of_template", token=env.name)
    paper.counters |= {counter for _, counter in kinds.values() if counter}
    text, numbers = paper.text, _Numbers(paper, within)
    edits: list[Edit] = []
    counted = [e for e in environments(text, kinds.keys()) if kinds[e.name][1]]
    for env in environments(text, kinds.keys() | {"proof"}):
        found = read_arguments(text, env.body_start, "o")
        assert found is not None
        note, closing = found[0][0].text if found[0][0] else "", "\\par "
        if env.name in kinds:
            title, counter = kinds[env.name]
            number = paper.shared.popleft() if counter == "equation" else numbers.step(counter, env.start) if counter else ""
            heading = title + (" " + number if number else "") + (" (" + note + ")" if note else "")
            if number:
                own = [x for x in _labels(text, env.body_start, env.body_end) if _key(x) not in paper.targets and next(e for e in reversed(counted) if e.holds(x.start)) == env]
                paper.register(own, _Target("theorem", number, note or title, title))
        else:
            heading, closing = note or t("papers.word.proof", paper.language), "\\par □\\par "
            heading += "" if heading.endswith((".", "。")) else "。 " if paper.zh else "."
        edits += [(env.start, found[1], "\\par \\textbf{" + heading + "} "), (env.body_end, env.end, closing)]
    edits += [(call.start, call.end, "") for call in calls(text, {"qedhere": ""})]
    paper.edit(edits)


def _sections(paper: Paper) -> None:
    text, numbers = paper.text, _Numbers(paper)
    edits: list[Edit] = []
    plain = [0, 0, 0]  # the numbers pandoc gives
    for call in calls(text, _COUNTING):
        if call.name not in _SECTIONS:
            counted = call.name in ("appendix", "numberwithin", "counterwithin") or (call.args[0].text in paper.counters and _whole(call) is not None)
            edits += [(call.start, call.end, "")] if counted else []
            continue
        if call.args[0] is not None:
            continue
        number, title = numbers.at(call.name, call.start), call.args[2]
        level = list(_SECTIONS).index(call.name)
        following = [*plain[:level], plain[level] + 1, *[0] * (2 - level)]
        if number == ".".join(map(str, following[: level + 1])):
            plain, star, before = following, "", ""
        else:  # after \appendix, \setcounter, \renewcommand{\thesection}
            star, before = "*", number + " "
        edits += [(call.start + 1 + len(call.name), title.start, star), (title.start + 1, title.start + 1, before)]
        labels = _labels(text, title.start, title.end) + _label_after(text, title.end)
        paper.register(labels, _Target("appendix" if numbers.appendix else "section", number, (call.args[1] or title).text))
    for call in calls(text, {"paragraph": "*", "subparagraph": "*"}):
        edits += [] if call.args[0] else [(call.end, call.end, "*")]
    edits += [(at, at + 1, "") for at, d in paper.definitions() if d.ended or d.name.removeprefix("the") in paper.counters]
    paper.edit(edits)


def _named(paper: Paper, target: _Target, number: str) -> str:
    if target.kind == "theorem":
        return target.name + " " + number
    return t(f"papers.word.reference.{target.kind}", paper.language, n=number)


def _reference(paper: Paper, command: str, target: _Target) -> str:
    """What ``\\command{label}`` prints for ``target``."""
    if command == "eqref" or (command == "labelcref" and target.kind == "equation"):
        return "(" + target.number + ")"
    if command == "subref":
        return (f"({target.part})" if paper.subfig else target.part) or target.number
    if command == "nameref":
        return target.title or "??"
    if command in ("autoref", "cref", "Cref"):
        return _named(paper, target, target.number)
    if "namecref" in command.lower():
        name = re.sub(r"[（(]\s*[)）]", "", _named(paper, target, "")).strip()
        return name if paper.zh else (name if "nameC" in command else name.lower()) + ("s" if command.endswith("s") else "")
    return target.number


def _references(paper: Paper) -> None:
    text, edits = paper.text, []
    modes = _modes(text)
    for call in calls(text, _REFERENCES):
        words, missing = _referred(paper, call, linked=modes[call.start] == _OUTSIDE)
        for code, key in dict.fromkeys(missing):
            paper.issue(call.start, code, key=key)
        edits.append((call.start, call.end, "\\text{" + words + "}" if modes[call.start] == _MATH else words))
    paper.edit(edits)


def _referred(paper: Paper, call: Call, *, linked: bool) -> tuple[str, list[tuple[str, str]]]:
    """What the reference ``call`` prints, and the entries (code, key) for what it cannot."""
    span = call.name in _RANGE_REF_COMMANDS
    given = [x.text for x in call.args[-2 if span else -1 :]]
    keys = [key.strip() for key in (given[0].split(",") if ("cref" in call.name.lower() and not span) or call.name == "autoref" else given)]
    if "page" in call.name.lower():
        return "??", [("page_reference", ", ".join(keys))]
    shown, missing = [], []
    for key in keys:
        target = paper.targets.get(_name(key))
        if target is None:
            missing.append(("reference_unresolved", key))
            shown.append("??")
            continue
        missing += _resolved(paper, _name(key), "title" if call.name == "nameref" else "number")
        missing += [("reference_unresolved", key)] if call.name == "nameref" and not target.title else []
        words = target.number if span else _reference(paper, call.name, target)
        shown.append("\\hyperref[" + _name(key) + "]{" + words + "}" if linked else words)
    if not span:
        return ("、" if paper.zh else ", ").join(shown), missing
    first = paper.targets.get(_name(keys[0]))
    return "–".join(shown) if first is None else _named(paper, first, "–".join(shown)), missing


def _resolved(paper: Paper, key: str, part: str) -> list[tuple[str, str]]:
    r"""Put into ``part`` of the target ``key``, its number or its title, what the references in it print (``\tag{\ref{a}$'$}``):
    no pass reads it again. The result: the entries for what those cannot print."""
    target = paper.targets[key]
    if part not in target.missing:
        text, edits, found = getattr(target, part), [], []
        setattr(target, part, "??")  # what a reference in it finds that leads back to it
        target.missing[part] = [("reference_unresolved", key)]
        for call in calls(text, _REFERENCES):
            words, missing = _referred(paper, call, linked=False)
            edits.append((call.start, call.end, words))
            found += missing
        source = Source.of(text, None, paper.source.store)
        source.edit(edits)
        setattr(target, part, source.text)
        target.missing[part] = found
    return target.missing[part]


def _bare_commands(paper: Paper) -> None:
    """``\\ttfamily 81.3``, ``\\small [a]``, ``\\selectfont{..}``: keep what is no argument of theirs from the commands before it."""
    text, math = paper.text, math_mask(paper.text)
    ends = [(at + 1 + len(name), skip_space(text, at + 1 + len(name))) for at, name in commands(text, _BARE) if not math[at]]
    paper.edit([(end, at, "\\/") for end, at in ends if text[at : at + 1] in tuple("*[{+-.0123456789") and text.count("\n", end, at) < 2])


def _anchors(paper: Paper) -> None:
    """Labels become link targets. In a float they stand in its caption: elsewhere they would change its layout."""
    text, edits = paper.text, []
    envs = environments(text)
    captions: dict[int, list[Call]] = {}
    for call in calls(text, {"caption": "*om"}):
        owner = _caption_owner(envs, call.start)
        if owner is not None:
            captions.setdefault(owner.start, []).append(call)
    titles = [call.args[2] for found in captions.values() for call in found]
    floats = [e for e in envs if e.name in _FLOATS or e.name in _SUBFLOATS or e.start in captions]
    for label in _labels(text):
        around = [e for e in reversed(floats) if e.holds(label.start)]
        if not around or any(a.start < label.start < a.end for a in titles):
            edits.append((label.start, label.end, _anchor(label)))
            continue
        own = next((captions[e.start] for e in around if e.start in captions), None)
        at = around[-1].start if own is None else next((c for c in reversed(own) if c.start < label.start), own[0]).args[2].start + 1
        edits += [(label.start, label.end, ""), (at, at, _anchor(label))]
    paper.edit(edits)


_PASSES = (
    _ensured_formulas, _values_and_citations, _shown_as_source, _pictures, _layout, _notes, _boxes, _captionof, _subfloat_commands, _lists, tables, _spaces, _symbols,
    _formula_fonts, _environments, _captions, _empty_floats, lambda paper: _Equations(paper).run(), _theorems, _sections, _references, _anchors, _bare_commands,
)  # fmt: skip


# ---- the whole


def _join_inputs(prepared: Prepared, source: Source, stack: tuple[str, ...]) -> None:
    edits: list[Edit] = []
    for call in calls(source.text, {"input": "m", "include": "m"}):
        name = call.args[0].text.strip().removesuffix(".tex") + ".tex"
        if name in prepared.sources and len(stack) < 8 and name not in stack:
            child = normalised(prepared.sources[name], f"{prepared.rel_dir}/{name}", source.store)
            _join_inputs(prepared, child, (*stack, name))
            edits.append((call.start, call.end, child))
    source.edit(edits)


def flatten(prepared: Prepared) -> WordSource:
    """Flatten and rewrite the checked sources of ``prepared`` into pandoc's one LaTeX input."""
    cited = bool(prepared.cite.bib_keys)
    main = render_main(
        WORD_TEMPLATE, paper_id=prepared.paper_id, toml=prepared.toml, template_id=prepared.template.id,
        bib=prepared.bib, has_citations=cited, disclosure=prepared.disclosure,
        present=[rel for rel in prepared.sources if rel.startswith("sections/")], pdf_id_seed=prepared.sources_sha256,
    )  # fmt: skip
    if cited:
        bibliography = "\\printbibliography\n" if prepared.bib.package == "biblatex" else f"\\bibliographystyle{{{prepared.bib.style}}}\n\\bibliography{{library}}\n"
        refs = "\\section*{" + t("papers.word.references", prepared.toml.paper_language) + "}\n\\hypertarget{orange-refs}{}\n"
        main = main.replace(bibliography, refs)
    store = Store()
    source = normalised(main, None, store)
    _join_inputs(prepared, source, ())
    paper = Paper(prepared, source)
    source = expand(source, _HANDLED, lambda token, origin, code: paper.report(origin, code, token=token))
    paper.source = normalised(source.text, None, store, origins=source.lines)  # what the macros brought
    for run in _PASSES:
        run(paper)
    out = store.restored(paper.source)
    return WordSource(out.text, out.lines, paper.figures, paper.issues, paper.counts)
