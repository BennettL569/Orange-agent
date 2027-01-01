r"""Prepare the checked LaTeX sources for the one-way Word export.

:func:`flatten` joins the sources into one text without comments (:mod:`~orange_core.papers.wordscan`), expands
its macros (:mod:`~orange_core.papers.wordmacros`) and runs the passes below. One of the first counts everything
and gives the labels their numbers (:mod:`~orange_core.papers.wordnumbers`); each of the others
makes one kind of construct explicit that pandoc would lose or leave without a number. Tables have their own
module (:mod:`~orange_core.papers.wordtables`). A pass describes its changes as edits and never pads them:
``Source.edit`` keeps neighbours apart and the lines right. What a pass does not know stays as it is, and
pandoc's log or the comparison of the words reports it.
"""

from __future__ import annotations

import itertools
import re
from bisect import bisect, bisect_left, bisect_right
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial
from operator import attrgetter

from orange_core.i18n import t
from orange_core.papers.build import MAIN_FILE, BuildIssue, Prepared, render_main
from orange_core.papers.cite import convert_citations, find_citations
from orange_core.papers.texscan import _RANGE_REF_COMMANDS, _SINGLE_REF_COMMANDS, read_group, skip_space
from orange_core.papers.wordlook import (
    LABEL_MARK,
    PICTURE_OPTIONS,
    TABLE_MARK,
    Place,
    TableRules,
    note_partial_rules,
    picture_places,
    table_rules,
)
from orange_core.papers.wordmacros import TAKES, Definition, definition_at, expand, read_main
from orange_core.papers.wordnumbers import (
    ALGORITHMS,
    COUNTING,
    FLOATS,
    LISTS,
    NUMBERED_MATH,
    OF_PACKAGES,
    SECTIONS,
    STYLE,
    SUBFLOAT_COMMANDS,
    SUBFLOATS,
    Counted,
    Label,
    formula_rows,
    label_name,
    numbers,
    read_options,
    subfloat_title,
)  # fmt: skip
from orange_core.papers.wordscan import (
    DIMEN,
    GLUE,
    PRIVATE,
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
)  # fmt: skip
from orange_core.papers.wordtables import (
    CELL_BOXES,
    LONGTABLES,
    TABLE_COMMANDS,
    TABLES,
    column_count,
    counting_columns,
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

_AS_SOURCE = ALGORITHMS | {
    "algorithmic", "algorithmic*", "tikzpicture", "tikzpicture*", "lstlisting", "lstlisting*", "minted", "minted*", "picture", "picture*",
    "pspicture", "pspicture*", "pgfpicture", "axis", "semilogxaxis", "semilogyaxis", "loglogaxis", "circuitikz", "forest",
}  # fmt: skip
_TEXT = {name: "m" for name in ("text", "textrm", "textbf", "textit", "textsf", "texttt", "textnormal", "mbox", "intertext", "shortintertext")}
_SIZES = ("tiny", "scriptsize", "footnotesize", "small", "normalsize", "large", "Large", "LARGE", "huge", "Huge")
# environments that only set the page -> their arguments
_WRAPPERS = {
    "threeparttable": "o", "tablenotes": "o", "multicols": "mo", "multicols*": "mo", "adjustbox": "om", "sloppypar": "", "samepage": "",
    "adjustwidth": "mm", "adjustwidth*": "mm",
} | dict.fromkeys(_SIZES, "")  # fmt: skip
_CAPTIONED_BOXES = {"minipage": "ooom", "center": "", "flushleft": "", "flushright": ""}
_FLOAT_BOXES = {"minipage": "ooom", "threeparttable": "o"}  # in a float they tell what belongs together, until it is split
# boxes -> the shape of their arguments; the last one is the content
_BOXES = {
    "resizebox": "*mmm", "scalebox": "mom", "fbox": "m", "mbox": "m", "framebox": "oom", "makebox": "oom", "raisebox": "moom",
    "rotatebox": "omm", "textls": "om", "rlap": "m", "llap": "m", "parbox": "ooomm", "colorbox": "omm", "fcolorbox": "ommm", "adjustbox": "mm",
}  # fmt: skip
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
_BARE = frozenset(_SIZES) | {"else", "or", "fi"} | frozenset(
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
# in the argument of a \\mathop: more than letters in a font
_STRUCTURE = re.compile(r"[_^]|\\(?!(?:math[a-z]+|text[a-z]*|operatorname|boldsymbol|bm|rm|bf|it|sf|tt|cal)(?![A-Za-z]))[A-Za-z]")
_MATH_NAMES = {
    "mathbbm": "\\mathbb", "nicefrac": "\\frac", "cfrac": "\\frac", "dbinom": "\\binom", "tbinom": "\\binom", "textsc": "\\text", "textnormal": "\\text",
    "hbox": "\\text", "hphantom": "\\phantom", "thinspace": "\\,", "negthinspace": "\\!", "thickspace": "\\;", "degree": "{}^{\\circ}", "textdegree": "{}^{\\circ}",
    "S": "\\text{§}", "P": "\\text{¶}", "copyright": "\\text{©}", "operatornamewithlimits": "\\operatorname*", "vcentcolon": ":",
} | dict.fromkeys(("mathrlap", "mathllap", "mathclap", "mathnormal", "smash", "mathstrut", "strut", "allowbreak", "nobreak"), "")  # fmt: skip
_REFERENCES = {name: "*m" for name in _SINGLE_REF_COMMANDS} | {name: "*mm" for name in _RANGE_REF_COMMANDS} | {"vpageref": "*oom", "subref": "*m"}
_CAPTIONS = {"caption": "*om", "subcaption": "*om"}
_ORANGE = {"ov": "m", "ovn": "m", "orangeraw": "m", "orangedisclosure": "", "orangedisclosuretext": ""}
_LINE_END = rf"\\\\\*?(?:\[[^][]*\]|\s*\[\s*{GLUE}\s*\])?"  # with its length
_SPACE = re.compile(rf"(?:{_LINE_END}|\\ |\\par(?![A-Za-z])|[ \t\u2003~])*")
_SPACE_BEFORE = re.compile(rf"(?:{_LINE_END}|\\ |\\par(?![A-Za-z])|[~\s])+$")
_SPACE_AFTER = re.compile(rf"(?:{_LINE_END}|\\ |\\par(?![A-Za-z])|[\s~])*")
_SPACE_IN_CELL = re.compile(r"(?:\\ |\\par(?![A-Za-z])|[\s~])*")  # a ``\\`` ends the row there
_KEPT_BOX = re.compile(r"\\setbox\s*(?:\d+|\\[A-Za-z]+)\s*=?\s*\\[hv](?:box|top)(?![A-Za-z])[^{}\\]*")
_LABEL_CALL = re.compile(r"\\label\s*\{[^{}]*\}")
_RELATIVE_WIDTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)?\s*\\(linewidth|textwidth|columnwidth|hsize)")
_FIXED_LENGTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)\s*(cm|mm|in|pt|bp|pc|em|px)?")
# commands taken for defined, by \ifdefined (with an entry) and \providecommand; not those of a class (\IEEEPARstart)
_HANDLED = frozenset().union(
    TABLE_COMMANDS, _BOXES, _LAYOUT, _LAYOUT_TAILS, _SPACES, _SYMBOLS, _MATH_NAMES, COUNTING, _REFERENCES, _CAPTIONS, _ORANGE,
    {"begin", "end", "includegraphics", "tag", "nonumber", "notag", "intertext", "shortintertext", "todo", "ding", "hskip", "texorpdfstring", "footnotemark", "footnotetext"},
)  # fmt: skip


@dataclass
class WordFigure:
    n: int
    path: str
    file: str
    source_file: str | None
    source_line: int | None
    place: Place = field(default_factory=Place)


@dataclass
class WordSource:
    tex: str
    line_map: list[tuple[str | None, int | None]]
    figures: list[WordFigure]
    issues: list[BuildIssue]
    counts: dict[str, int]
    rules: list[TableRules] = field(default_factory=list)  # of the tables with a mark, by its number (``flatten(…, marked=True)``)


@dataclass
class Paper:
    """The text on its way through the passes, and what they found out."""

    prepared: Prepared
    source: Source
    front: str = ""  # what the main file does before its first section, with its macros expanded
    issues: list[BuildIssue] = field(default_factory=list)
    figures: list[WordFigure] = field(default_factory=list)
    rules: list[TableRules] = field(default_factory=list)
    labels: dict[str, Label] = field(default_factory=dict)
    marks: dict[str, Counted] = field(default_factory=dict)  # private character -> what is counted there
    theorems: set[str] = field(default_factory=set)  # the environments
    counts: dict[str, int] = field(default_factory=lambda: {"equations": 0, "figures": 0, "tables": 0, "layout_ignored": 0})
    subfig: bool = False  # \\subfloat of that package or \\subfigure of the old one: \\subref prints (a), otherwise a
    targets: bool = False  # whether to leave link targets for wordfinish

    @property
    def text(self) -> str:
        return self.source.text

    @property
    def main(self) -> str:
        """The main file of the template, without its comments: what it loads and declares holds in the sections."""
        return _uncommented(self.prepared.generated.get(MAIN_FILE, ""))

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
            severity="warning", stage="word", code=code, file=origin[0], line=origin[1], key=None if key is None else written(key),
            token=None if token is None else written(token), detail=None if detail is None else written(detail),
        ))  # fmt: skip

    def issue(self, offset: int, code: str, **about: str) -> None:
        self.report(self.source.place(offset), code, **about)

    def once(self, code: str, name: str) -> None:
        r"""An entry for the first ``\name``, one for the paper."""
        first = next((at for at, _ in commands(self.text, {name})), None)
        if first is not None and not any((issue.code, issue.token) == (code, "\\" + name) for issue in self.issues):
            self.issue(first, code, token="\\" + name)

    def mark(self, thing: Counted) -> str:
        """The private character that stands for ``thing`` in the text."""
        char = self.source.store.mark("counted")
        self.marks[char] = thing
        return char

    def marked(self, offset: int) -> Counted | None:
        return self.marks.get(self.text[offset : offset + 1])

    def words(self, title: Argument) -> str:
        return "".join(ch for ch in _LABEL_CALL.sub("", title.text) if ch not in self.marks)


def _uncommented(text: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", text)


def _labels(text: str, start: int = 0, end: int | None = None) -> list[Call]:
    return [c for c in calls(text, {"label": "m"}) if start <= c.start and c.end <= (len(text) if end is None else end)]


def _label_after(text: str, i: int) -> list[Call]:
    at = skip_space(text, i)
    found = read_arguments(text, at + 6, "m") if re.compile(r"\\label(?![A-Za-z])").match(text, at) else None
    return [] if found is None else [Call(at, "label", *found)]


def _targets(text: str) -> list[Call]:
    """The labels, also those a pass has made a link target already."""
    return [c for c in calls(text, {"label": "m", "hypertarget": "mm"}) if c.name == "label" or not c.args[1].text]


def _anchor(label: Call) -> str:
    return "\\hypertarget{" + label.args[0].text + "}{}"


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
        elif (value := values.get(call.args[0].text.strip())) is not None:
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


def _outermost(envs: list[Env]) -> Iterator[Env]:
    done = 0
    for env in envs:
        if env.start >= done:
            done = env.end
            yield env


def _source_kept(paper: Paper) -> None:
    """What is shown as source goes, as it is written, behind a private character at its end: the walk changes what counts in it."""
    edits: list[Edit] = []
    for env in _outermost(environments(paper.text, _AS_SOURCE)):
        source = paper.source.part(env.start, env.end)
        found = read_arguments(paper.text, env.body_start, "o" if env.name == "lstlisting" else "")
        if found is not None and any(found[0]) and (code := PRIVATE.match(paper.text, found[1])) and (written := paper.source.store.item(code[0]).words):
            source.edit([(env.body_start - env.start, found[1] - env.start, written)])  # in the text the macros of the options are expanded
        edits.append((env.body_end, env.body_end, paper.source.store.put("source", source)))
    paper.edit(edits)


def _caption_blocks(paper: Paper) -> None:
    """``subcaptionblock`` is a ``subfigure`` or ``subtable``, whichever the float around it holds."""
    text, edits = paper.text, []
    floats = environments(text, FLOATS)
    for env in environments(text, {"subcaptionblock"}):
        parent = next((e for e in reversed(floats) if e.holds(env.start)), None)
        edits += _renamed(text, env, "sub" + FLOATS[parent.name]) if parent else []
    paper.edit(edits)


def _definitions(paper: Paper) -> None:
    r"""A command with a ``#1`` in its arguments defines something (``\newtcolorbox``, ``\titleformat``): pandoc would stop there."""
    text, edits, done = paper.text, [], 0
    addresses = [call.args[0] for call in calls(text, {"url": "m", "nolinkurl": "m", "path": "m", "href": "mm"})]
    places = [found.start() for found in re.finditer(r"(?<![\\#])#+\d", text) if not any(a.start < found.start() < a.end for a in addresses)]
    for found in re.finditer(r"\\[A-Za-z@]+\*?", text) if places else ():
        end = found.end()
        while found.start() >= done and (group := next(filter(None, (read_group(text, skip_space(text, end), opener) for opener in "{[")), None)):
            end = group[1]
        if any(found.start() < at < end for at in places):
            paper.issue(found.start(), "command_skipped", token=found[0])
            edits.append((found.start(), end, ""))
            done = end
    paper.edit(edits)


def _shown_as_source(paper: Paper) -> None:
    """Algorithms and drawings: the caption with its number, then the LaTeX source, which no later pass can see."""
    text, edits = paper.text, []
    for env in _outermost(environments(text, _AS_SOURCE)):
        inside = text[env.start : env.end]
        steps = environments(inside, {"algorithmic", "algorithmic*"})  # a label in there names a line, which Word does not number
        above = "".join(_anchor(label) for label in _labels(inside) if not any(e.holds(label.start) for e in steps))
        for call in calls(inside, _CAPTIONS):
            title, algorithm = paper.words(call.args[2]), paper.marked(env.start + call.args[2].start + 1)
            if algorithm is not None:
                algorithm.title = title
                title = t("papers.word.caption.algorithm", paper.language, n=algorithm.shown) + title
            above += f"\\par {title}\n"
        paper.issue(env.start, "environment_as_source", detail=env.name)
        edits.append((env.start, env.end, above + "\n\\begin{verbatim}\n" + text[env.body_end - 1] + "\n\\end{verbatim}\n"))
    paper.edit(edits)


def _words_of_numbers(paper: Paper) -> None:
    r"""What stands at a number, the title of a theorem, the label of an item, a ``\tag``, goes through the passes for text
    here: they run before it comes back into the text."""
    places = {id(paper.marks[ch]): paper.source.place(at) for at, ch in enumerate(paper.text) if ch in paper.marks}
    things = [*paper.marks.values(), *(label.thing for label in paper.labels.values() if label.thing)]
    done: dict[str, str] = {}
    for thing in things:
        tag = thing.number  # of a formula that has a \tag: it still stands in the text, and has its entries there
        for part in ("number", "shown", "name", "form"):
            if "\\" not in (words := getattr(thing, part)):
                continue
            front, end = ("$\\text{", "}$") if part == "shown" and thing.kind == "equation" else ("", "")
            if front + words not in done:
                lines = [places.get(id(thing), (None, None))] * (words.count("\n") + 1)
                inner = Paper(paper.prepared, Source(front + words + end, lines, paper.source.store), issues=[] if front and tag in paper.text else paper.issues)
                for run in (_ensured_formulas, _layout, _boxes, _spaces, _symbols, _formula_fonts):
                    run(inner)
                done[front + words] = inner.text[len(front) : len(inner.text) - len(end)]
            setattr(thing, part, done[front + words])


def _pictures(paper: Paper) -> None:
    edits: list[Edit] = []
    places = picture_places(paper.text, paper.main, paper.prepared.figure_data, map(_uncommented, paper.prepared.template_files.values()))
    told: set[str] = set()
    for call in calls(paper.text, {"includegraphics": "*oom"}):
        path = call.args[3].text.strip()
        n = len(paper.figures) + 1
        place = places[call.start]
        paper.figures.append(WordFigure(n, path, f"fig-{n}", *paper.source.place(call.start), place))
        kept, ignored = [], []
        for key, value in read_options(",".join(x.text for x in call.args[1:3] if x)).items():
            written = f"{key}={value}" if value else key
            size = _picture_size(key, value) if key in ("width", "height") else value
            if key in ("width", "height", "scale", "keepaspectratio") and size is not None:
                kept.append(f"{key}={size}" if size else key)
            elif key not in PICTURE_OPTIONS or key in place.unread:
                ignored.append(written)
        if ignored:
            paper.issue(call.start, "figure_option_ignored", token=path, detail=", ".join(ignored))
        for width in place.around:  # one entry for each width, not for each picture in it
            if width not in told:
                paper.issue(call.start, "width_unknown", token=path, detail=width)
                told.add(width)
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
    paper.once("colour_lost", "color")
    edits: list[Edit] = [(e.start, e.end, "") for e in envs if e.name == "comment"]
    kinds: dict[int, tuple[Call, str]] = {}  # the captions after a \\captionsetup{type=table} or a \\captionof{table}: each is one
    typed: dict[int, str] = {}
    for call in calls(text, {"captionsetup": "om", "captionof": "*mom"}):
        options = read_options(call.args[1].text) if call.name == "captionsetup" else {"type": call.args[1].text.strip()}
        if options.get("labelformat") == "empty" or not options.keys().isdisjoint(("name", "figurename", "tablename")):  # Word shows the label Orange counts
            paper.issue(call.start, "command_skipped", token=text[call.start : call.end])
        kind = options.get("type", options.get("type*", "")) if call.name == "captionof" or call.args[0] is None else ""
        holder = next((e for e in reversed(envs) if e.holds(call.start)), None)
        owner = _caption_owner(envs, call.start)
        if kind in ("figure", "table") and (owner is None or owner.name in FLOATS):
            if call.name == "captionsetup":
                typed[call.start] = "\\captionsetup{" + kind + "}"  # for _captionof, which takes it away
            later = calls(text, {"caption": "*"}, call.end, group_end(text, call.end, holder.body_end if holder else len(text)))
            kinds.update((c.start, (c, kind)) for c in later if _caption_owner(envs, c.start) == owner)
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
                words = note.args[1].text if note.name == "footnotetext" else _LABEL_CALL.sub("", note.args[1].text)  # they stay there
                edits += [(call.start, call.end, "\\footnote{" + words + "}")]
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
    kept = _KEPT_BOX.finditer(text) if next(commands(text, {"box", "copy", "unhbox", "unvbox", "unhcopy", "unvcopy", "usebox"}), None) is None else ()
    for found in kept:  # kept and never used: a way to hide it
        if (content := read_arguments(text, found.end(), "m")) is not None:
            paper.issue(found.start(), "command_skipped", token=text[found.start() : content[1]])
            edits.append((found.start(), content[1], ""))
    paper.edit(edits)
    for name, code in {"colorbox": "command_skipped", "fcolorbox": "command_skipped", "textcolor": "colour_lost"}.items():
        paper.once(code, name)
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
    floats = environments(paper.text, FLOATS)
    edits: list[Edit] = []
    for call in calls(paper.text, SUBFLOAT_COMMANDS):
        parent = next((e for e in reversed(floats) if e.holds(call.start)), None)
        if parent is None:
            continue
        content = call.args[-1]
        paper.subfig |= call.name != "subcaptionbox"
        caption = subfloat_title(call.name, call.args)
        kind = "subtable" if call.name == "subtable" or FLOATS[parent.name] == "table" else "subfigure"
        edits.append((call.start, content.start + 1, f"\\begin{{{kind}}}{{0pt}}"))
        edits.append((content.end - 1, call.end, f"\\caption{{{caption.text if caption else ''}}}\\end{{{kind}}}"))
    boxes = environments(paper.text, SUBFLOATS | {"minipage"})
    for env in {next((box for box in reversed(boxes) if box.holds(at)), None) for at, _ in commands(paper.text, {"subcaption"})} - {None}:
        parent = next((e for e in reversed(floats) if e.holds(env.start)), None)
        given = read_arguments(paper.text, env.body_start, "ooom")
        if parent and given and env.name == "minipage" and not any(box.name in SUBFLOATS and box.holds(env.start) for box in boxes):
            kind = "sub" + FLOATS[parent.name]
            edits += [(env.start, given[1], f"\\begin{{{kind}}}{{0pt}}"), (env.body_end, env.end, f"\\end{{{kind}}}")]
    paper.edit(edits)


# ---- lists

_WORD_LABEL = re.compile(rf"(\(?){STYLE}\*([.)])")


def _lists(paper: Paper) -> None:
    text, edits = paper.text, []
    lists, in_table = environments(text, LISTS), environments(text, TABLES)
    in_cells = [box for box in environments(text, CELL_BOXES) if any(table.holds(box.start) for table in in_table)]
    items: dict[int, list[Call]] = {env.start: [] for env in lists}
    for call in calls(text, {"item": "o"}):
        around = [env for env in lists if env.holds(call.start)]
        if around:
            end = skip_space(text, call.end, newlines=False) if call.args[0] else call.end + (paper.marked(call.end) is not None)
            items[around[-1].start].append(Call(call.start, "item", call.args, end))
    for env in lists:
        options = read_arguments(text, env.body_start, "o")
        assert options is not None
        kind, inline = env.name.removesuffix("*"), env.name.endswith("*")
        if kind == "enumerate" and not inline and any(box.holds(env.start) for box in in_cells):  # it becomes lines of the cell
            edits.append((env.body_start, options[1], ""))
            edits += [(i.start, i.end, "\\item[{" + number.shown + "}]") for i in items[env.start] if not i.args[0] and (number := paper.marked(i.end - 1))]
        elif kind == "enumerate":
            edits += _enumeration(paper, env, items[env.start], [e.name for e in lists if e.holds(env.start)], options[1])
        elif kind in ("tablenotes", "list", "trivlist"):  # paragraphs, each with its label
            for item in items[env.start]:
                number = paper.marked(item.end - 1)
                label, raised = item.args[0].text if item.args[0] else number.shown if number else "", "\\textsuperscript" if kind == "tablenotes" else ""
                edits.append((item.start, item.end, "\\par " + (f"{raised}{{{label}}} " if label else "")))
            if kind != "tablenotes":  # what stands before the first item sets the list
                first = items[env.start][0].start if items[env.start] else env.body_end
                edits += [(env.start, first, ""), (env.body_end, env.end, "\\par ")]
        else:
            edits.append((env.start, options[1], "") if inline else (env.body_start, options[1], ""))
            for item in items[env.start]:
                label = item.args[0].text.strip() if item.args[0] else None
                if kind == "description" and label is None and not inline:  # pandoc wants a label
                    edits.append((item.start, item.end, "\\item[] "))
                elif inline:
                    edits.append((item.start, item.end, ("" if kind == "description" else "• ") if label is None else label + " "))
                elif label is not None and kind == "itemize":
                    plain = label.strip("{}").replace(" ", "") in _BULLETS
                    edits.append((item.start + 5, item.end, "{}" if plain else " {" + label + "}" + paper.source.store.mark("label") + " " * bool(label)))
        if inline:
            edits.append((env.body_end, env.end, ""))
    paper.edit(edits)


def _enumeration(paper: Paper, env: Env, items: list[Call], around: list[str], begin_end: int) -> list[Edit]:
    """``enumerate`` in the lists ``around``: the labels Word can count itself stay; others become text."""
    found = [None if item.args[0] else paper.marked(item.end - 1) for item in items]
    numbered = [item for item in found if item is not None]
    first = numbered[0] if numbered else Counted("item", form="", n=1)
    style, inline = _WORD_LABEL.fullmatch(first.form), env.name.endswith("*")
    goes_on = all(item.form == first.form and item.n == first.n + n for n, item in enumerate(numbered))
    as_text = inline or style is None or style[2] in ("fnsymbol", "chinese") or not goes_on
    edits: list[Edit] = []
    begin = ""
    if not as_text:
        sample = style[1] + {"arabic": "1", "roman": "i", "Roman": "I", "alph": "a", "Alph": "A"}[style[2]] + style[3]  # type: ignore[index]
        begin = "" if first.form == "\\arabic*." and not around else f"[{sample}]"  # in a list pandoc would take the style of its level
        level = min(sum(name.startswith("enumerate") for name in around), 3)
        begin += f"\\setcounter{{enum{('i', 'ii', 'iii', 'iv')[level]}}}{{{first.n - 1}}}" if first.n != 1 else ""
    elif not inline:
        edits += _renamed(paper.text, env, "itemize")
    begun = False
    for item, number in zip(items, found, strict=True):
        printed = number.shown if number else item.args[0].text.strip() if item.args[0] else ""
        if inline:
            edits.append((item.start, item.end, printed + " "))
        elif as_text:
            edits.append((item.start + 5, item.end, " {" + printed + "}" + paper.source.store.mark("label") * bool(printed) + " "))
        elif number is None:  # LaTeX does not count it: a paragraph of the item before
            edits.append((item.start, item.end, "\\par {" + printed + "} " if printed else "\\par "))
        else:
            edits.append((item.end - 1, item.end, ""))
            if item is not items[0] and not begun:
                edits.append((item.start, item.start, "\\begin{enumerate}" + begin))
        begun = begun or number is not None
    moved = not as_text and found[0] is None
    edits.append((env.start, begin_end, "") if inline or moved else (env.body_start, begin_end, begin))
    return edits


def _renamed(text: str, env: Env, name: str) -> list[Edit]:
    begin, end = text.rfind("{", 0, env.body_start), text.rfind("{", 0, env.end)
    return [(begin + 1, env.body_start - 1, name), (end + 1, env.end - 1, name)]


# ---- floats


def _own_caption(text: str, envs: list[Env], box: Env) -> bool:
    parts = [e for e in envs if e.name in SUBFLOATS]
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
            out.append(Env(word[1] if word is not None and word[1] in TAKES else "{", open_[-1], open_[-1] + 1, *found.span()))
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
    boxed = [(call.start, call.end) for call in calls(text, SUBFLOAT_COMMANDS)]
    parts = [*boxed, *((e.start, e.end) for e in envs if e.name in SUBFLOATS)]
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
        inside = any(e.name in TABLES | SUBFLOATS | ALGORITHMS for e in around) or any(a < call.start < b for a, b in boxed)
        if name not in ("figure", "table") or inside:
            continue
        outer = next((e for e in around if e.name in FLOATS), None)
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
        elif outer is not None and FLOATS[outer.name] == name:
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


def _space_behind(text: str, env: Env, envs: Iterable[Env]) -> int:
    """Where the space behind ``env``, one of ``envs``, ends."""
    in_table = any(e.name in TABLES and e.holds(env.start) for e in envs)
    return (_SPACE_IN_CELL if in_table else _SPACE_AFTER).match(text, env.end).end()  # type: ignore[union-attr]


def _environments(paper: Paper) -> None:
    text = paper.text
    envs = environments(text)
    floats = [e for e in envs if e.name in FLOATS]
    titles = list(calls(text, _CAPTIONS | {"captionof": "*mom"})) if floats else []
    edits: list[Edit] = []
    for env in envs:
        shape, begin, end = _WRAPPERS.get(env.name), "", ""
        in_float = env.name in _FLOAT_BOXES and any(e.holds(env.start) for e in floats)
        if in_float and not any(c.start < env.start < c.end for c in titles):
            continue  # _split_floats
        if env.name in FLOATS:
            edits += _renamed(text, env, FLOATS[env.name])
            if env.name.startswith("wrap") and (found := read_arguments(text, env.body_start, "omom")) is not None:
                edits.append((env.body_start, found[1], ""))
        elif env.name in ("threeparttable", "tablenotes"):
            end = "\\par "
        elif env.name == "minipage":
            shape, begin, end = "ooom", "" if in_float else "\\par ", "\\par "
        elif env.name in SUBFLOATS and (found := read_arguments(text, env.body_start, "ooom")) is not None:
            edits.append((env.body_start, found[1], "{0pt}" if env.name.startswith("subfigure") else ""))
            if env.name.startswith("subfigure"):  # a space between two of them would be a column of its own
                end_of_space = _space_behind(text, env, envs)
                edits.append((env.end, end_of_space, "\n" * ("\n" in text[env.end : end_of_space])))
        if shape is not None and (found := read_arguments(text, env.body_start, shape)) is not None:
            edits += [(env.start, found[1], begin), (env.body_end, env.end, end)]
    paper.edit(edits)


def _caption_owner(envs: list[Env], offset: int) -> Env | None:
    before = envs[: bisect(envs, offset, key=attrgetter("start"))]
    return next((e for e in reversed(before) if e.holds(offset) and (e.name in FLOATS or e.name in SUBFLOATS | LONGTABLES)), None)


def _captions(paper: Paper) -> None:
    text = paper.text
    envs = environments(text)
    edits: list[Edit] = []
    captions: list[tuple[Call, Env]] = []
    subs: list[tuple[Call, Env]] = []
    parts = {e.start: [p.start for p in envs if p.name.startswith("subtable") and e.holds(p.start)] for e in envs if e.name == "table"}
    for call in calls(text, _CAPTIONS | {"captionof": "*mom"}):  # the last: one that has no box of its own
        owner, kind = _caption_owner(envs, call.start), call.args[1].text.strip() if call.name == "captionof" else ""
        title, thing = call.args[-1], paper.marked(call.args[-1].start + 1)
        start = title.start + 1 + (thing is not None)
        if thing is not None and thing.kind == "algorithm" and (owner is None or kind):  # it is a line of its own, not that of a picture
            thing.title = paper.words(call.args[-2] or title)
            edits += [(call.start, start, "\\par " + t("papers.word.caption.algorithm", paper.language, n=thing.shown)), (title.end - 1, title.end, "\\par ")]
            continue
        if owner is None or (kind and (kind not in ("figure", "table") or owner.name not in FLOATS)):
            continue
        edits += [(start + a, start + b, new) for a, b, new in _one_paragraph(text[start : title.end - 1])]
        if thing is not None:
            thing.title = paper.words(call.args[-2] or title)
        if owner.name in SUBFLOATS or call.name == "subcaption" or (thing is not None and thing.part):
            subs.append((call, owner))
            continue
        long = owner.name in LONGTABLES
        again = long and any(o.start == owner.start for _, o in captions)
        prefix = ""
        if thing is not None:
            if thing.kind + "s" in paper.counts:
                paper.counts[thing.kind + "s"] += not again
            prefix = t(f"papers.word.caption.{thing.kind}", paper.language, n=thing.shown)
        if parts.get(owner.start):  # pandoc would give it to one of the parts: it stands above or below them, or between those of two titles
            words, end = paper.source.part(start, title.end - 1), (_label_after(text, title.end) or [title])[0].end
            words.edit(_one_paragraph(words.text))
            whole = "\\begin{orangecaption}" + prefix + "{" + words.text + "}" + text[title.end : end] + "\\end{orangecaption}"
            boxes = [e for e in [*envs, *_groups(text)] if owner.holds(e.start) and e.holds(call.start)]
            content = [*parts[owner.start], *(e.start for e in envs if e.name in TABLES and owner.holds(e.start))]
            if min(content) < call.start < max(content) and all(map(_can_be_cut, boxes)):  # what follows has a title of its own
                edits.append((call.start, end, _apart(boxes, "\\end{table}" + whole + "\\begin{table}")))
            else:
                at = owner.start if call.start < min(content) else owner.end
                edits += [(call.start, end, ""), (at, at, whole)]
            continue
        captions.append((call, owner))
        if again:  # pandoc knows one title: a further one is a row
            spec = read_arguments(text, owner.body_start, "om")
            edits.append((call.start, start, f"\\multicolumn{{{column_count(spec[0][1].text) if spec else 1}}}{{c}}{{" + prefix))
        else:
            edits += [(call.start, title.start, "\\caption" + ("*" if call.args[0] and not long else "")), (title.start + 1, start, prefix)]
    edits += _sub_captions(paper, envs, subs)
    for env in envs:
        if env.name == "figure" and any(env.start <= o.start < env.end for _, o in subs) and not any(env.start <= o.start < env.end for _, o in captions):
            edits.append((env.body_end, env.body_end, "\\caption*{}"))  # pandoc would repeat that of the last part
        if env.name.startswith("subtable"):
            edits += [(env.start, env.body_start, ""), (env.body_end, _space_behind(text, env, envs), "\\par ")]
        if env.name == "longtable*":
            edits += _renamed(text, env, "longtable")
    paper.edit(edits + _split_floats(text, envs, captions))
    _captions_below(paper)


def _captions_below(paper: Paper) -> None:
    """pandoc takes the last caption in a figure for that of the figure: it has to stand behind those of its parts."""
    text, edits = paper.text, []
    envs = environments(text)
    parts = [e.start for e in envs if e.name in SUBFLOATS]
    for call in calls(text, _CAPTIONS):
        owner = _caption_owner(envs, call.start)
        if owner is not None and owner.name == "figure" and any(call.start < part < owner.end for part in parts):
            end = (_label_after(text, call.end) or [call])[0].end
            edits += [(call.start, end, ""), (owner.body_end, owner.body_end, paper.source.part(call.start, end))]
    paper.edit(edits)


def _one_paragraph(title: str) -> list[Edit]:
    """A paragraph end in a caption stops pandoc: it becomes a line break, or nothing at an end of the caption."""
    edits: list[Edit] = []
    space = r"(?:\\ |\s)*"
    for found in re.finditer(rf"\\\\|{space}(?:(?:\n[ \t]*\n|\\par(?![A-Za-z])){space})+", title):
        if found[0] == "\\\\":  # "par" may follow it
            continue
        inside = title[: found.start()].strip() and title[found.end() :].strip()
        edits.append((found.start(), found.end(), "\\newline " if inside else ""))
    return edits


def _sub_captions(paper: Paper, envs: list[Env], subs: list[tuple[Call, Env]]) -> list[Edit]:
    text, edits, done = paper.text, [], set()
    for call, owner in subs:
        parent = next((e for e in envs if e.name in FLOATS and e.start <= owner.start and owner.end <= e.end), None)
        if parent is None:
            continue
        title, part = call.args[-1], paper.marked(call.args[-1].start + 1)
        mark, start = f"{part.shown} " if part else "", title.start + 1 + (part is not None)
        if parent is owner or owner.name.startswith("subtable"):
            labels = _label_after(text, title.end) if parent is owner else [] if owner.start in done else _labels(text, owner.start, owner.end)
            done.add(owner.start)
            edits += [(label.start, label.end, "") for label in labels]
            before, after = "\\par ", "\\par "
            inside = [*(e.start for e in envs if e.name in TABLES and owner.holds(e.start)), *(at for at, _ in commands(text, {"includegraphics"}, owner.body_start, owner.body_end))]
            if parent.name == "table" and not any(e.name in TABLES and e.holds(call.start) for e in envs):  # all alike, above their tables or below them
                name = "orangecaption" if min((c.start for c, o in subs if o is owner)) < min(inside, default=owner.end) else "orangebelow"
                before, after = f"\\begin{{{name}}}", f"\\end{{{name}}}"
            edits += [(call.start, start, f"{before}{''.join(map(_anchor, labels))}{mark}"), (title.end - 1, title.end, after)]
        else:
            edits += [(call.start, title.start, "\\caption"), (title.start + 1, start, mark)]
    return edits


def _can_be_cut(box: Env) -> bool:
    return box.name in _CAPTIONED_BOXES or box.name in _FLOAT_BOXES or box.name == "{"


def _apart(boxes: list[Env], new: str) -> str:
    """``new`` between two floats, in ``boxes``: they are closed before it and opened again. The ``_FLOAT_BOXES`` go anyway."""
    names = [e.name for e in sorted(boxes, key=lambda e: e.start) if e.name not in _FLOAT_BOXES]
    around = [("{", "}") if name == "{" else (f"\\begin{{{name}}}", f"\\end{{{name}}}") for name in names]
    return "".join(end for _, end in reversed(around)) + new + "".join(begin for begin, _ in around)


def _cut(text: str, boxes: list[Env], left: Call | Env, right: Call | Env, *, before: bool = False) -> list[int]:
    """Where a float can be cut between ``left`` and ``right``: behind the boxes that hold only the left one (``before``: before those of the right one)."""
    if before:
        at = min([right.start, *(e.start for e in boxes if e.holds(right.start) and not e.holds(left.start))])
    else:
        at = max([left.end, *(e.end for e in boxes if e.holds(left.start) and not e.holds(right.start))])
        at = next((label.end for label in _label_after(text, at)), at)
    return [at] if all(_can_be_cut(e) for e in boxes if e.holds(at)) else []


def _kind(title: Call, env: Env) -> str:
    return title.args[1].text.strip() if title.name == "captionof" else env.name  # type: ignore[union-attr]


def _at(at: int) -> Env:
    return Env("", at, at, at, at)


def _split_floats(text: str, envs: list[Env], captions: list[tuple[Call, Env]]) -> list[Edit]:
    """pandoc keeps one caption and one table of a float: a float with more becomes several, each of the kind of its caption. The ``_FLOAT_BOXES`` go."""
    edits: list[Edit] = []
    in_order = [(found, [e.start for e in found]) for found in (sorted(boxes, key=lambda e: e.start) for boxes in (envs, _groups(text)))]
    for env in envs:
        if env.name in _FLOAT_BOXES and (found := read_arguments(text, env.body_start, _FLOAT_BOXES[env.name])) is not None:
            edits += [(env.start, found[1], ""), (env.body_end, env.end, "\\par ")]
    for env in envs:
        own = [call for call, owner in captions if owner is env]
        if not own or env.name not in FLOATS:
            continue
        inside, braces = (found[bisect_right(at, env.start) : bisect_left(at, env.body_end)] for found, at in in_order)
        boxes = [*inside, *braces]
        tabulars = [e for e in inside if e.name in TABLES and not any(o.name in TABLES and o.holds(e.start) for o in inside)]
        pictures = (at for at, _ in commands(text, {"includegraphics"}, env.body_start, env.body_end))
        content = sorted([*pictures, *(e.start for e in inside if e.name not in _CAPTIONED_BOXES and e.name not in _FLOAT_BOXES)])
        full = [e for e in boxes if bisect_right(content, e.start) < bisect_left(content, e.body_end)]
        parts = {e.start for e in inside if e.name.startswith("subfigure")}
        kinds = {at: "figure" for at in content} | {e.start: "table" if e.name in {*TABLES, "subtable"} else "" for e in inside if e.start not in parts}
        if len(own) < 2 and len(content) < 2:
            continue
        above = own[0].start < min(content, default=env.end)  # its titles stand above what they are for
        cuts = [(env.body_start, env.name)]
        for first, second in itertools.pairwise(own):
            kind = _kind(second, env)
            alone = [any(e.holds(a.start) and not e.holds(b.start) for e in full) for a, b in ((first, second), (second, first))]
            below = bisect_left(content, cuts[-1][0]) < bisect_left(content, first.start)  # but not this one
            before = above and not below and (alone[1] or not alone[0])  # a box with its title and its picture is whole
            left, right = first, second
            if not any(alone) and _kind(first, env) != kind:  # between a title and one of the other kind the pictures or tables tell
                between = [at for at in content if first.end <= at < second.start]
                turn = next((n for n, at in enumerate(between) if kinds[at] == kind), len(between))
                before = turn > 0
                left, right = _at(between[turn - 1]) if turn else first, _at(between[turn]) if 0 < turn < len(between) else second
            cuts += [(at, kind) for at in _cut(text, boxes, left, right, before=before)]
        for (start, kind), end in zip(cuts[:], [*(at for at, _ in cuts[1:]), env.body_end], strict=True):
            mine, here = [call for call in own if start <= call.start < end], [at for at in content if start <= at < end]
            if not mine:
                continue
            # what stands before or behind the box of a title is not what the title is for; a part has its number
            box = next((e for e in sorted(full, key=lambda e: -e.start) if e.holds(mine[0].start)), None)
            if box is None and len(mine) == 1 and (own_kind := _kind(mine[0], env)) != env.name:  # a ``\captionof`` for one of the things in the float
                order = sorted([*here, mine[0].start])
                n = order.index(mine[0].start)
                fits = [at == mine[0].start or kinds[at] in (own_kind, "") for at in order]
                first = max((i + 1 for i in range(n) if not fits[i]), default=0)
                last = min((i for i in range(n, len(order)) if not fits[i]), default=len(order))
                cuts += [(at, own_kind) for at in (_cut(text, boxes, _at(order[first - 1]), _at(order[first]), before=True) if first else [])]
                cuts += [(at, env.name) for at in (_cut(text, boxes, _at(order[last - 1]), _at(order[last]), before=True) if last < len(order) else [])]
                continue
            other = [at for at in here if box is not None and at < box.start]
            if other and parts.isdisjoint(other):
                cuts += [(at, kind) for at in _cut(text, boxes, _at(other[-1]), mine[0], before=True)]
            box = next((e for e in sorted(full, key=lambda e: -e.start) if e.holds(mine[-1].start)), None)
            below = here and here[0] < mine[-1].start  # without a box: a title below its pictures
            other = [at for at in here if at >= (box.end if box is not None else mine[-1].end if below else end)]
            if kind == "figure" and other and (end == env.body_end or parts.isdisjoint(other)):  # pandoc puts the title below all
                cuts += [(at, kind) for at in _cut(text, boxes, mine[-1], _at(other[0]))]
        cuts = sorted({*cuts})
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
        ends = [*(at for at, _ in cuts[1:]), env.body_end]
        # pandoc would repeat the title of the last part below one that has none
        bare = ["\\caption*{}" * (any(a <= at < b for at in parts) and not any(a <= call.start < b for call in own)) for (a, _), b in zip(cuts, ends, strict=True)]
        edits.append((env.body_end, env.body_end, bare[-1]))
        for title, (_, now), (at, kind) in zip(bare, cuts, cuts[1:], strict=False):
            new = _apart([e for e in boxes if e.holds(at)], f"{title}\\end{{{now}}}\n\\begin{{{kind}}}")
            space = _SPACE_BEFORE.search(text, max(0, at - 200), at)  # beside a picture it would halve it
            edits.append((space.start() if space else at, _SPACE.match(text, at).end(), new))  # type: ignore[union-attr]
        if cuts[-1][1] != env.name:
            edits.append((env.body_end, env.end, f"\\end{{{cuts[-1][1]}}}"))
    return edits


def _empty_floats(paper: Paper) -> None:
    """A float without a picture or table is its caption: Word would get a table without rows."""
    text, edits = paper.text, []
    envs = environments(text)
    captions = [(call, owner) for call in calls(text, _CAPTIONS) if (owner := _caption_owner(envs, call.start)) is not None]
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
        own = [call for call, owner in captions if owner.start == env.start]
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
    ends = [env.body_end for env in environments(paper.text, FLOATS.keys() | _FLOAT_BOXES.keys())]  # beside a picture it would halve it
    paper.edit([(found.start(), at, "") for at in ends if (found := _SPACE_BEFORE.search(paper.text, max(0, at - 200), at))])


def _symbols(paper: Paper) -> None:
    text, edits = paper.text, []
    modes = _modes(text)
    for call in calls(text, dict.fromkeys(_SYMBOLS, "") | {"ding": "m"}):
        symbol = _DINGS.get(call.args[0].text.strip()) if call.name == "ding" else _SYMBOLS[call.name]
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
    shown = [(start, end) for start, _, _, end in math_spans(text) if text.startswith("$$", start) or not text.startswith(("$", "\\("), start)]
    for call in calls(text, {"mathop": "m"}):
        if math[call.start] and _STRUCTURE.search(call.args[0].text):  # pandoc keeps only the letters in it, and does not say so
            edits.append((call.start, call.args[0].start, ""))
        if text[skip_space(text, call.end) :].startswith(("_", "^")) and any(start < call.start < end for start, end in shown):
            edits.append((call.end, call.end, "\\limits"))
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
            if found[0] in ("\\(", "\\)"):  # of a formula in the text of this one: there pandoc would end this one, which \\( began
                edits.append((at, found.end(), "$"))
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


def _equations(paper: Paper) -> None:
    """Each numbered row gets its number as text at its end, and an anchor before the formula."""
    text, edits = paper.text, []
    envs = environments(text)
    found = [(e.name, e.start, e.body_start, e.body_end, e.end) for e in envs if e.name.removesuffix("*") in NUMBERED_MATH or e.name == "displaymath"]
    found += [("displaymath", *span) for span in math_spans(text) if text.startswith(("\\[", "$$"), span[0])]
    for name, start, body_start, body_end, end in found:
        opening, body, closing = text[start:body_start], text[body_start:body_end], text[body_end:end]
        if (name == "displaymath" or name.endswith("*")) and next(commands(body, {"tag", "label", "nonumber", "notag"}), None) is None:
            continue
        out = anchors = ""
        for a, b, following, _, words in formula_rows(body, name.removesuffix("*")):
            number = paper.marked(body_start + a)
            row = Source.of(body[a + (number is not None) : b], None, paper.source.store)
            anchors += "".join(map(_anchor, _labels(row.text)))
            row.edit((x.start, x.end, "") for x in calls(row.text, {"label": "m", "tag": "*m", "nonumber": "", "notag": ""}))
            if number is not None:
                stripped = re.sub(r"(?<!\\)((?:\\\\)*)\s+$", r"\1", row.text)  # `\\ ` is a space
                out += stripped + "\\qquad\\text{" + number.shown + "}" + row.text[len(stripped) :]
            else:
                out += row.text
            if words is None:
                out += body[b:following]
            else:  # the formula stops for a line of text
                out = re.sub(r"\\\\\s*$", "", out) + closing + "\n\\par " + words.args[0].text + "\n" + opening
        edits.append((start, end, anchors + opening + out + closing))
    for env in envs:
        if env.name == "subequations":
            edits += [(env.start, env.body_start, ""), (env.body_end, env.end, "")]
    paper.edit(edits)


# ---- theorems, headings, references


def _theorems(paper: Paper) -> None:
    text, edits = paper.text, []
    for env in environments(text, paper.theorems | {"proof"}):
        found = read_arguments(text, env.body_start, "o")
        assert found is not None
        note = found[0][0] if found[0][0] and found[0][0].text else None
        start, closing = found[1], "\\par "
        if (theorem := paper.marked(start)) is not None:
            start += 1
            theorem.title = paper.words(note) if note else theorem.name
            heading = theorem.name + (" " + theorem.shown if theorem.shown else "") + (" (" + note.text + ")" if note else "")
        else:
            heading, closing = note.text if note else t("papers.word.proof", paper.language), "\\par □\\par "
            heading += "" if heading.endswith((".", "。")) else "。 " if paper.zh else "."
        edits += [(env.start, start, "\\par \\textbf{" + heading + "} "), (env.body_end, env.end, closing)]
    edits += [(call.start, call.end, "") for call in calls(text, {"qedhere": ""})]
    paper.edit(edits)


def _sections(paper: Paper) -> None:
    text = paper.text
    edits: list[Edit] = []
    plain = [0, 0, 0]  # the numbers pandoc gives
    headings = list(calls(text, dict.fromkeys(SECTIONS, "*om")))
    highest = 0 if any(call.name == "chapter" for call in headings) else 1
    for call in headings:
        title, heading = call.args[2], paper.marked(call.args[2].start + 1)
        if heading is None:
            continue
        heading.title = paper.words(call.args[1] or title)
        level = SECTIONS[call.name] - highest
        following = [*plain[:level], plain[level] + 1, *[0] * (2 - level)] if level < 3 else plain
        star, before = "*", ""
        if heading.shown and level < 3 and 0 not in following[:level] and heading.shown == ".".join(map(str, following[: level + 1])):
            plain, star = following, ""
        elif heading.shown:  # after \appendix, \setcounter, \renewcommand{\thesection}
            before = heading.shown + " "
        edits += [(call.start + 1 + len(call.name), title.start, star), (title.start + 1, title.start + 2, before)]
    paper.edit(edits)


def _named(paper: Paper, thing: Counted, number: str) -> str:
    if thing.kind == "theorem":
        return thing.name + " " + number
    return t(f"papers.word.reference.{thing.kind}", paper.language, n=number) if thing.kind else number


def _reference(paper: Paper, command: str, thing: Counted) -> str:
    """What ``\\command{label}`` prints for ``thing``."""
    if command == "eqref" or (command == "labelcref" and thing.kind == "equation"):
        return "(" + thing.number + ")"
    if command == "subref":
        return (f"({thing.part})" if paper.subfig else thing.part) or thing.number
    if command == "nameref":
        return thing.title
    if command in ("autoref", "cref", "Cref"):
        return _named(paper, thing, thing.number)
    if "namecref" in command.lower():
        name = re.sub(r"[（(]\s*[)）]", "", _named(paper, thing, "")).strip()
        return name if paper.zh else (name if "nameC" in command else name.lower()) + ("s" if command.endswith("s") else "")
    return thing.number


def _references(paper: Paper) -> None:
    text, edits = paper.text, []
    for n, call in enumerate(calls(text, {"footnote": "om"}), start=1):  # Word counts them, whatever \thefootnote says
        if (note := paper.marked(call.args[1].start + 1)) is not None:
            note.number = note.number or str(n)
    modes, targets = _modes(text), {target.args[0].text for target in _targets(text)}
    for call in calls(text, _REFERENCES):
        words, missing = _referred(paper, call, targets if modes[call.start] == _OUTSIDE else ())
        for code, key in dict.fromkeys(missing):
            paper.issue(call.start, code, key=key)
        edits.append((call.start, call.end, "\\text{" + words + "}" if modes[call.start] == _MATH else words))
    paper.edit(edits)


def _referred(paper: Paper, call: Call, targets: Collection[str] = (), depth: int = 0) -> tuple[str, list[tuple[str, str]]]:
    """What the reference ``call`` prints, with a link to what is in ``targets``, and the entries (code, key) for what it cannot."""
    span = call.name in _RANGE_REF_COMMANDS
    given = [x.text for x in call.args[-2 if span else -1 :]]
    keys = given[0].split(",") if ("cref" in call.name.lower() and not span) or call.name == "autoref" else given
    if "page" in call.name.lower():
        return "??", [("page_reference", ", ".join(key.strip() for key in keys))]
    part = "title" if call.name == "nameref" else "number"
    shown, missing, first = [], [], None
    for key in keys:
        label = paper.labels.get(name := label_name(key)) or paper.labels.get(name.strip())
        thing = None if label is None else label.named if part == "title" else label.thing
        if thing is None or not getattr(thing, part) or depth > 50:  # titles that name each other in a row: nobody writes that many
            missing.append(("reference_unresolved", key.strip()))
            shown.append("??")
            continue
        first = first or thing
        missing += _resolved(paper, key, thing, part, depth)
        words = thing.number if span else _reference(paper, call.name, thing)
        shown.append("\\hyperref[" + label.anchor + "]{" + words + "}" if label is not None and label.anchor in targets else words)
    return ("、" if paper.zh else ", ").join(shown) if not span else "–".join(shown) if first is None else _named(paper, first, "–".join(shown)), missing


def _resolved(paper: Paper, key: str, thing: Counted, part: str, depth: int) -> list[tuple[str, str]]:
    r"""Put into ``part`` of ``thing``, its number or its title, what the references in it print (``\tag{\ref{a}$'$}``):
    no pass reads it again. The result: the entries for what those cannot print."""
    if part not in thing.missing:
        text, edits, found = getattr(thing, part), [], []
        setattr(thing, part, "??")  # what a reference in it finds that leads back to it
        thing.missing[part] = [("reference_unresolved", key)]
        for call in calls(text, _REFERENCES):
            words, missing = _referred(paper, call, depth=depth + 1)
            edits.append((call.start, call.end, words))
            found += missing
        source = Source.of(text, None, paper.source.store)
        source.edit(edits)
        setattr(thing, part, source.text)
        thing.missing[part] = found
    return thing.missing[part]


def _bare_commands(paper: Paper) -> None:
    """``\\ttfamily 81.3``, ``\\small [a]``, ``\\selectfont{..}``: keep what is no argument of theirs from the commands before it. And ``#``."""
    text, math = paper.text, math_mask(paper.text)
    ends = [(at + 1 + len(name), skip_space(text, at + 1 + len(name))) for at, name in commands(text, _BARE) if not math[at]]
    edits: list[Edit] = [(end, at, "\\/") for end, at in ends if text[at : at + 1] in tuple("*[{+-.0123456789") and text.count("\n", end, at) < 2]
    if "#" in text:  # what a definition that could not be read leaves: pandoc makes no file of it
        edits += [(found.start(), found.end(), "\\#") for found in re.finditer(r"\\.|#", text, re.S) if found[0] == "#"]
    paper.edit(edits)


def _anchors(paper: Paper) -> None:
    """Labels become link targets. In a float they stand in its caption: elsewhere they would change its layout."""
    text, edits = paper.text, []
    envs = environments(text)
    captions: dict[int, list[Call]] = {}
    for call in calls(text, {"caption": "*om"}):
        owner = _caption_owner(envs, call.start)
        if owner is not None:
            captions.setdefault(owner.start, []).append(call)
    floats = [e for e in envs if e.name in FLOATS or e.name in SUBFLOATS or e.start in captions]
    reach = [*itertools.accumulate((e.body_end for e in floats), max)]  # no float from the first to this one goes further
    targets = _targets(text)
    offsets, formulas = [target.start for target in targets], {}  # a label in a formula -> where the formula starts
    for start, _, _, end in sorted(math_spans(text)):
        formulas.update((at, formulas.get(at, start)) for at in offsets[bisect(offsets, start) : bisect(offsets, end)])
    last = {label.args[0].text: label for label in targets}  # LaTeX takes the last one of a name, and a target is there once
    for label in targets:
        if last[label.args[0].text] is not label:
            edits.append((label.start, label.end, ""))
        if last[label.args[0].text] is not label or label.name != "label":
            continue
        around, n = [], bisect(floats, label.start, key=attrgetter("start"))  # the innermost first
        while n and reach[n - 1] > label.start:
            n -= 1
            around += [floats[n]] if floats[n].holds(label.start) else []
        if (at := formulas.get(label.start)) is not None:
            edits += [(label.start, label.end, ""), (at, at, _anchor(label))]
            continue
        if not around or any(c.args[2].start < label.start < c.args[2].end for e in around for c in captions.get(e.start, ())):
            edits.append((label.start, label.end, _anchor(label)))
            continue
        own = next((captions[e.start] for e in around if e.start in captions), None)
        at = around[-1].start if own is None else next((c for c in reversed(own) if c.start < label.start), own[0]).args[2].start + 1
        edits += [(label.start, label.end, ""), (at, at, _anchor(label))]
    paper.edit(edits)


def _note_rules(paper: Paper) -> None:
    note_partial_rules(paper.source)


def _table_notes(paper: Paper) -> None:
    """What stands below the last table of a float, or the title of that part, is a note to it, with a style of its own."""
    text, edits = paper.text, []
    for env in environments(text, {"table"}):
        last = max((e.end for e in environments(text, TABLES | {"orangebelow"}) if env.holds(e.start)), default=None)
        note = text[last : env.body_end] if last is not None else ""
        words = re.sub(r"\\hypertarget\{[^{}]*\}|\\[A-Za-z]+\*?|[{}\s\\]", "", note)
        whole = note.count("{") == note.count("}") and len(re.findall(r"\\begin\s*\{", note)) == len(re.findall(r"\\end\s*\{", note))
        if words and whole and "\\caption" not in note:
            edits += [(last, last, "\\begin{orangenote}"), (env.body_end, env.body_end, "\\end{orangenote}")]
    paper.edit(edits)


def _finish_marks(paper: Paper) -> None:
    """A link target behind each label of a list that is text, and in each table whose rules pandoc does not draw: ``wordfinish`` looks for them."""
    labels = [at for at, _ in private_items(paper.source, "label")]
    paper.edit([(at, at + 1, f"\\hypertarget{{{LABEL_MARK}{n}}}{{}}") for n, at in enumerate(labels) if paper.targets])
    edits: list[Edit] = []
    for at, rules, others in table_rules(paper.source):
        edits += others
        if rules is not None and paper.targets:
            edits.append((at, at, f"\\hypertarget{{{TABLE_MARK}{len(paper.rules)}}}{{}}"))
            paper.rules.append(rules)
    paper.edit(edits)


_PASSES = (
    _values_and_citations, _source_kept, _caption_blocks, line_ends, _ensured_formulas, counting_columns, partial(numbers, handled=_HANDLED | _BARE), _shown_as_source, _definitions, _pictures, _layout, _notes, _boxes, _words_of_numbers,
    _captionof, _subfloat_commands, _lists, _note_rules, tables, _spaces, _symbols, _formula_fonts, _environments, _captions, _empty_floats, _equations, _theorems, _sections, _references, _anchors, _bare_commands, _table_notes, _finish_marks,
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


def flatten(prepared: Prepared, *, marked: bool = False) -> WordSource:
    """Flatten and rewrite the checked sources of ``prepared`` into pandoc's one LaTeX input. ``marked``: with the link targets
    ``wordfinish`` looks for."""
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
    paper = Paper(prepared, source, targets=marked)
    known = _HANDLED.union(*(names for package, names in OF_PACKAGES.items() if re.search(r"(?<![\\A-Za-z])" + package, paper.main)))
    files = dict.fromkeys([*prepared.sources, *prepared.generated], "")  # of Orange: they set no switch
    main_file = read_main(paper.main, store, files | {name: _uncommented(text) for name, text in prepared.template_files.items()})
    paper.front = main_file.text
    source = expand(source, known, lambda token, origin, code: paper.report(origin, code, token=token), main_file)
    paper.source = normalised(source.text, None, store, origins=source.lines)  # what the macros brought
    for run in _PASSES:
        run(paper)
    out = store.restored(paper.source)
    return WordSource(out.text, out.lines, paper.figures, paper.issues, paper.counts, paper.rules)
