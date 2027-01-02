"""The sample paper of an official template → the marker text of Orange (``docs/dev/WRITING.md`` §5a). Pure; the
sample is read, never executed.

* **Preamble: edited in place.** Title, authors, abstract, keywords, running heads and made-up values (a
  conference, a date) are replaced or removed wherever they stand; every other byte stays, because the class may need it.
* **Document part up to the first heading: rebuilt** from what Orange knows (:data:`KEPT`, :data:`WRAPPERS`) — an
  unknown command there is text of the sample. What is left out is named. From the first heading on stand the sections
  of the paper.

How the class writes its authors is read from what the sample uses, not from the name of the class. Where Orange
cannot fill a place, the mapping says so (:attr:`Mapped.notes`) instead of guessing.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from orange_core.papers.sanitize import check_environment_name
from orange_core.papers.templates import Front
from orange_core.papers.texscan import code_view, control_words, group_end, skip_space

__all__ = ["Mapped", "Sample", "class_values", "convert", "in_use", "read_sample", "sample_lines", "switches", "view", "without_authors"]

_WORD = re.compile(r"\\([A-Za-z@]+)")
_TITLE = re.compile(r"(?i)(?:icml|c|cn|zh|ch)?title")
_AUTHOR = re.compile(
    r"(?i).*(?:author|affil|institut|e-?mail|address|orcid|thanks|correspond|collaboration|equalcont).*"
    r"|ead|corref|cormark|cortext|fntext|fnref|fnmark|homepage"
)
_ABSTRACT = re.compile(r"(?i)(?:c|cn|zh|ch|onecol)?abstract\*?")
_KEYWORDS = re.compile(r"(?i)(?:icml|ieee|c|cn|zh|ch)?(?:keywords?|indexterms)\*?")
#: The same again in another language, or a second kind of it.
_SECOND = re.compile(r"(?i)\w*(?<!graphical)abstract\*?|(?:e|en|eng|english)_?(?:title|keywords?)\*?")
_SHORT_TITLE = re.compile(r"(?i)titlerunning|shorttitle|runningtitle|icmltitlerunning|headertitle")
_SHORT_AUTHORS = re.compile(r"(?i)authorrunning|shortauthors?|runningauthors?|leadauthor")
_MADE_UP = frozenset(
    "journal acmJournal acmConference acmBooktitle acmDOI acmISBN acmYear acmVolume acmNumber acmArticle acmMonth acmPrice "
    "acmSubmissionID setcopyright copyrightyear received revised accepted ccsdesc volume issue pubyear doi date markboth "
    "markright ConfName ConfAcronym ConfDate ConfCity PaperNo JourName JourVol".split()
)
#: Commands of the document part that stay, with the number of their arguments.
KEPT = {
    "maketitle": 0, "IEEEpeerreviewmaketitle": 0, "IEEEdisplaynontitleabstractindextext": 0, "linenumbers": 0,
    "onecolumn": 0, "flushbottom": 0, "raggedbottom": 0, "sloppy": 0, "mainmatter": 0, "noindent": 0, "clearpage": 0,
    "newpage": 0, "smallskip": 0, "medskip": 0, "bigskip": 0, "thispagestyle": 1, "pagestyle": 1, "pagenumbering": 1,
    "vspace": 1, "hspace": 1, "setcounter": 2, "setlength": 2, "addtolength": 2,
}  # fmt: skip
#: Environments around the title block, or around the whole text: they stay open until the end of it.
WRAPPERS = frozenset({"frontmatter", "@twocolumnfalse", "multicols", "CJK", "CJK*"})
#: Commands whose argument holds the title block.
_HOLDERS = frozenset({"twocolumn", "IEEEtitleabstractindextext"})
_HEADINGS = frozenset({"section", "chapter", "part", "bibliography", "printbibliography", "appendix", "IEEEraisesectionheading"})
_DEFINES = r"\\(?:def|gdef|(?:re)?newcommand\*?|DeclareRobustCommand\*?)\s*\{?\s*\\"
_LENGTH = re.compile(r"\s*-?[\d.]*\s*(?:pt|in|cm|mm|em|ex|bp|pc|sp|\\[A-Za-z]+)(?:\s*(?:plus|minus)\s*[\d.]+\s*[a-z]+)*")
_DEFINE = frozenset("newcommand renewcommand providecommand DeclareRobustCommand DeclareMathOperator def gdef edef xdef let newif setlength addtolength".split())
#: Commands of the preamble whose arguments are not the title block.
_SETUP = frozenset(
    "newenvironment renewenvironment newtheorem AtBeginDocument AtEndDocument AddToHook PassOptionsToPackage PassOptionsToClass "
    "usepackage RequirePackage documentclass hypersetup setcounter input include".split()
)
_LOADS = re.compile(r"\\(documentclass|LoadClass|usepackage|RequirePackage)(?:WithOptions)?\s*(?:\[([^\[\]]*)\]\s*)?\{([^{}]*)\}")
_INPUT = re.compile(r"\\(?:input|include)\b\s*(?:\{([^{}]+)\}|([\w./-]+))")
_NEW_ENV = re.compile(
    r"\\(?:re)?newenvironment\*?\s*\{([^{}]+)\}|\\(?:newtheorem|newfloat|DeclareFloatingEnvironment|lstnewenvironment|"
    r"NewDocumentEnvironment|DeclareDocumentEnvironment|NewEnviron)\*?\s*(?:\[[^\[\]]*\]\s*)?\{([^{}]+)\}"
)
_CJK = re.compile(r"ctex\w*|xeCJK|CJK\w*")
_XELATEX = re.compile(r"ctex\w*|xeCJK|fontspec|unicode-math|xltxtra|xunicode|mathspec")
_LUALATEX = re.compile(r"luatexja\S*|luacode|luaotfload|lualatex-math|lua-ul")
#: Classes that print the day of the build when the sample sets no date.
_DATED = frozenset({"article", "report", "ctexart", "ctexrep"})
_STAGE = re.compile(r"(?i)\w*(?:final|camera|review|anonym|submission|preprint|accept|manuscript|blind)\w*")
#: Parts that a venue asks for, as the headings, files and environments of a sample name them.
_ASKED_FOR = re.compile(
    r"(?i)checklist|statement|ethic|reproducib|broader.?impact|limitation|availab|author.?contribution|funding|competing|"
    r"conflict|declaration|suppl|biograph|highlight|consent|disclosure|声明|作者贡献|基金|伦理|利益冲突|作者简介|可用性|补充材料|检查表|清单"
)


_MOST_PIECES, _MOST_LINES = 500, 30
#: Where the style is not named like the class.
_STYLE_OF_CLASS = {"llncs": "splncs04", "elsarticle": "elsarticle-num", "acmart": "ACM-Reference-Format"}


def _of_title_block(name: str) -> bool:
    return any(pattern.fullmatch(name) for pattern in (_ABSTRACT, _KEYWORDS, _SECOND, _AUTHOR))


def _concerns(name: str) -> bool:
    return name in _MADE_UP or _of_title_block(name) or any(p.fullmatch(name) for p in (_TITLE, _SHORT_TITLE, _SHORT_AUTHORS))


@lru_cache(maxsize=8)
def view(text: str) -> str:
    """What TeX reads as commands and text: without comments, verbatim text, URLs and ``\\iffalse … \\fi``."""
    code = code_view(text)
    start, depth, spans = 0, 0, []
    for offset, name in control_words(code, at_letter=True):
        if depth == 0:
            if name == "iffalse":
                start, depth = offset, 1
        elif name == "fi" or (name == "else" and depth == 1):
            depth -= 1
            if depth == 0:
                spans.append((start, offset + 1 + len(name)))
        elif name.startswith("if") and name not in ("ifthenelse", "iff"):
            depth += 1
    out, done = [], 0
    for a, b in spans:
        out += [code[done:a], re.sub(r"[^\n]", " ", code[a:b])]
        done = b
    return "".join(out) + code[done:]


@dataclass(frozen=True)
class _Group:
    bracket: str
    start: int
    end: int
    code: str = field(repr=False)

    @property
    def text(self) -> str:
        return self.code[self.start + 1 : self.end - 1]


def _arguments(code: str, i: int, most: int = 99) -> tuple[int, list[_Group]]:
    """The arguments behind a command, options too, and where they end."""
    found: list[_Group] = []
    if code[i : i + 1] == "*":
        i += 1
    while most:
        j = skip_space(code, i)
        if j >= len(code) or code[j] not in "[{" or re.search(r"\n\s*\n", code[i:j]):
            break
        end = group_end(code, j, code[j])
        if end is None:
            break
        found.append(_Group(code[j], j, end, code))
        most -= code[j] == "{"
        i = end
    return i, found


def _definition(code: str, name: str, i: int) -> tuple[str, int]:
    """Name and end of what ``\\newcommand``, ``\\def``, ``\\let``, ``\\setlength`` … define: their text is not that of the sample."""
    i = skip_space(code, i + 1 if code[i : i + 1] == "*" else i)
    target = re.compile(r"\{?\s*\\([A-Za-z@]+|.)\s*\}?\s*").match(code, i)
    if target is None:
        return "", _arguments(code, i)[0]
    i = target.end()
    if name == "let":
        other = re.compile(r"=?\s*\\(?:[A-Za-z@]+|.)").match(code, i)
        return target[1], other.end() if other else i
    if name in ("def", "gdef", "edef", "xdef"):
        brace = code.find("{", i, i + 500)
        end = group_end(code, brace) if brace >= 0 else None
        return target[1], i if end is None else end
    return target[1], i if name == "newif" else _arguments(code, i)[0]


def _loaded(code: str) -> list[tuple[str, str, re.Match[str]]]:
    return [(name.strip(), m[2] or "", m) for m in _LOADS.finditer(code) for name in m[3].split(",") if name.strip()]


def in_use(text: str, styles: Mapping[str, str]) -> dict[str, str]:
    """Those of the class and style files (name without ending → text) that the sample loads, also by one another."""
    found: dict[str, str] = {}
    todo = [view(text)]
    while todo:
        for name, _, _ in _loaded(todo.pop()):
            stem = name.rpartition("/")[2]
            if stem in styles and stem not in found:
                found[stem] = styles[stem]
                todo.append(view(styles[stem]))
    return found


@dataclass(frozen=True)
class Sample:
    """What the list of samples says about one."""

    document_class: str
    options: str
    bibliography: str
    anonymous: bool
    reason: str | None
    """Why Orange cannot build it: ``biblatex``, ``lualatex``."""


def read_sample(text: str) -> Sample | None:
    """``None``: not the sample of a paper."""
    code = view(text)
    loaded = _loaded(code)
    document = next(((name, options) for name, options, m in loaded if m[1] == "documentclass"), None)
    if document is None or not re.search(r"\\begin\s*\{document\}", code):
        return None
    names = [name for name, _, _ in loaded]
    lua = any(_LUALATEX.fullmatch(n) for n in names) or "\\directlua" in code
    return Sample(
        document_class=document[0],
        options=" ".join(document[1].split()),
        bibliography=_reference_style(text, code, []) or "",
        anonymous=re.search(r"(?i)anonym", document[1]) is not None or re.search(r"(?i)\\author\s*\{\s*anonym", code) is not None,
        reason="biblatex" if "biblatex" in names else "lualatex" if lua else None,
    )


@dataclass
class Mapped:
    main: str
    front: Front
    style: str
    """For ``\\bibliographystyle``; ``-``: a style file sets it."""
    engine: str
    languages: list[str]
    environments: list[str]
    notes: list[dict[str, Any]]
    """``{code, items}``, worded as ``papers.template.note.<code>``."""
    sample_text: list[str]
    """Words of the sample's title and authors: none of them may be in a paper."""


@dataclass
class _Front:
    """What was found of the title block, in both parts of the sample."""

    title: str | None = None
    authors: list[str] = field(default_factory=list)
    abstract: list[str] | None = None
    keywords: list[str] | None = None
    short_title: str | None = None
    short_authors: str | None = None
    second: list[str] = field(default_factory=list)
    made_up: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)


_SEPARATORS = ((r"\\sep\b", "sep"), (r"\\and\b", "and"), (r"[;；]", "semicolon"))


def _separator(body: str) -> str:
    return next((name for pattern, name in _SEPARATORS if re.search(pattern, body)), "comma")


class _Mapper:
    def __init__(self, text: str, read: Callable[[str], str | None]) -> None:
        code = view(text)
        begin = re.search(r"\\begin\s*\{document\}", code)
        end = re.search(r"\\end\s*\{document\}", code)
        assert begin is not None  # read_sample
        self.read = read
        self.inserted: set[str] = set()
        self.f = _Front()
        self.preamble = text[: begin.start()]
        self.document = text[begin.end() : end.start() if end else len(text)]

    def reads(self, code: str) -> None:
        """Note in ``code`` where the environments end and where there are parts of the title block."""
        self.ends: dict[str, list[tuple[int, int]]] = {}
        for m in re.finditer(r"\\end\s*\{([^{}]*)\}", code):
            self.ends.setdefault(m[1].strip(), []).append(m.span())
        self.parts = [m.start() for m in re.finditer(r"\\(?:(?:sub)?section|title|author|maketitle)\b|abstract\}", code)]

    def end_of(self, name: str, after: int, stop: int | None = None) -> tuple[int, int] | None:
        """Where ``\\end{name}`` stands behind ``after``."""
        spans = self.ends.get(name, [])
        at = bisect_left(spans, (after, 0))
        return spans[at] if at < len(spans) and (stop is None or spans[at][1] <= stop) else None

    # --- the title block: the same commands in both parts

    def command(self, name: str, source: str, start: int, end: int, args: list[_Group]) -> str | None:
        """What stands in the place of a command of the title block, ``source[start:end]``; ``None``: it is none."""
        f = self.f
        if not args or not _concerns(name):
            return None
        text = source[start:end]
        if _TITLE.fullmatch(name):
            f.words.append(text)
            if f.title is not None:
                return ""
            f.title = name
            short = args[0].bracket == "[" and "=" not in args[0].text  # not “mode = title” (Elsevier's cas classes)
            return f"\\{name}" + ("@@ORANGE_TITLE_OPTION@@" if short else "") + "{@@ORANGE_TITLE@@}"
        if (running := self.running(name, text, f"\\{name}{{")) is not None:
            return running
        if _SECOND.fullmatch(name) and not _ABSTRACT.fullmatch(name):
            f.second.append("\\" + name)
            return ""
        if _ABSTRACT.fullmatch(name):
            return self.abstract(f"\\{name}{{", "}", "\\" + name, text)
        if _KEYWORDS.fullmatch(name):
            return self.keywords(f"\\{name}{{", "}", text)
        if name in _MADE_UP:
            f.made_up.append("\\" + name)
            return "\\date{}" if name == "date" else ""
        return self.author(text)

    def environment(self, name: str, text: str, body: str) -> str | None:
        """The same for an environment."""
        begin, end = f"\\begin{{{name}}}", f"\\end{{{name}}}"
        if _ABSTRACT.fullmatch(name):
            return self.abstract(begin, end, name, body)
        if _KEYWORDS.fullmatch(name):
            return self.keywords(begin, end, body)
        if _SECOND.fullmatch(name):
            self.f.second.append(name)
            return ""
        return self.author(text) if _AUTHOR.fullmatch(name) else None

    def running(self, name: str, text: str, opening: str) -> str | None:
        f = self.f
        if _SHORT_TITLE.fullmatch(name):
            f.words.append(text)
            if f.short_title is not None:
                return ""
            f.short_title = opening
            return "@@RUNNING_TITLE@@"
        if _SHORT_AUTHORS.fullmatch(name):
            f.words.append(text)
            if f.short_authors is not None:
                return ""
            f.short_authors = opening
            return "@@ORANGE_RUNNING@@"
        return None

    def author(self, text: str) -> str:
        self.f.words.append(text)
        self.f.authors.append(text)
        return "@@ORANGE_AUTHORS@@" if len(self.f.authors) == 1 else ""

    def abstract(self, opening: str, closing: str, name: str, body: str) -> str:
        if self.f.abstract is not None:
            self.f.second.append(name)
            return ""
        self.f.abstract = [opening, closing]
        code = view(body)
        for m in _WORD.finditer(code):  # keywords inside the abstract (LLNCS)
            if self.f.keywords is not None:
                break
            end, args = _arguments(code, m.end())
            if m[1] == "begin" and args and _KEYWORDS.fullmatch(args[0].text.strip()):
                self.keywords(f"\\begin{{{args[0].text.strip()}}}", f"\\end{{{args[0].text.strip()}}}", body[args[0].end :])
            elif args and _KEYWORDS.fullmatch(m[1]):
                self.keywords(f"\\{m[1]}{{", "}", body[m.start() : end])
        return "@@ORANGE_ABSTRACT@@"

    def keywords(self, opening: str, closing: str, body: str) -> str:
        if self.f.keywords is not None:
            return ""
        code = view(body)  # a sample may explain the separator in a comment only
        has_words = re.search(r"\w", _WORD.sub(" ", code)) is not None
        self.f.keywords = [opening, _separator(code if has_words else body), closing]
        return "@@ORANGE_KEYWORDS@@"

    # --- the two parts

    def map_preamble(self) -> str:
        text = self._utf8(self._insert(self.preamble, holds=re.compile(r"\\(?:title|icmltitle|author)\b\s*[\[{]")))
        code = view(text)
        self.reads(code)
        out: list[str] = []
        done = i = 0
        while (m := _WORD.search(code, i)) is not None:
            name, start = m[1], m.start()
            new: str | None = None
            if name in _DEFINE:
                target, i = _definition(code, name, m.end())
                if name == "renewcommand":
                    new = self.running(target, text[start:i], f"\\renewcommand{{\\{target}}}{{")
            elif name in _SETUP:
                i = _arguments(code, m.end())[0]
            elif name == "begin":
                i, new = self._environment_at(text, code, m)
            else:
                end, args = _arguments(code, m.end())
                new = self.command(name, text, start, end, args)
                i = end if new is not None else m.end()
            if new is not None:
                out += [text[done:start], new]
                done = i
            i = max(i, start + 1)
        return "".join(out) + text[done:]

    @staticmethod
    def _utf8(text: str) -> str:
        """The files are kept as UTF-8, whatever they were."""
        for m in reversed(list(_LOADS.finditer(view(text)))):
            if m[3].strip() == "inputenc" and m[2] and m[2].strip() != "utf8":
                text = text[: m.start(2)] + "utf8" + text[m.end(2) :]
        return text

    def _environment_at(self, text: str, code: str, m: re.Match[str]) -> tuple[int, str | None]:
        """The environment that begins at ``m``: where it ends, and what stands in its place."""
        after, args = _arguments(code, m.end(), 1)
        if not args:
            return m.end(), None
        name = args[0].text.strip()
        close = self.end_of(name, after) if _of_title_block(name) else None
        if close is None:
            return after, None
        return close[1], self.environment(name, text[m.start() : close[1]], text[after : close[0]])

    def map_document(self) -> tuple[str, str]:
        """The title block as the sample arranges it, and what closes after the text."""
        self.document = self._insert(self.document)
        self.code = view(self.document)
        self.reads(self.code)
        self.out: list[str] = []
        self.open: list[str] = []
        self.after = self._walk(0, len(self.code))
        closing = [f"\\end{{{name}}}" for name in reversed(self.open)]
        return "\n".join(x for x in self.out if x), "\n".join(closing)

    def _insert(self, text: str, *, holds: re.Pattern[str] | None = None, depth: int = 0) -> str:
        """``text`` with the files that it inputs (in the preamble only one that ``holds`` the title block), each
        once: files that input one another many times would grow without end."""
        out: list[str] = []
        done = 0
        seen: set[str] = set()
        for m in _INPUT.finditer(view(text)):
            name = (m[1] or m[2]).strip()
            inner = self.read(name) if depth < 3 and name not in self.inserted and name not in seen else None
            seen.add(name)
            if inner is not None and (holds is None or holds.search(view(inner))):
                self.inserted.add(name)
                out += [text[done : m.start()], inner if holds else self._insert(inner, depth=depth + 1)]
                done = m.end()
        return "".join(out) + text[done:]

    def _walk(self, i: int, stop: int, depth: int = 0) -> int:
        """Up to the first heading, which it returns."""
        code, out = self.code, self.out
        while (m := _WORD.search(code, i, stop)) is not None:
            self._loose(code[i : m.start()])
            name, start = m[1], m.start()
            if name in _HEADINGS:
                return start
            if name == "begin":
                end, new = self._environment_at(self.document, code, m)
                if new is not None:
                    out.append(new)
                    i = end
                    continue
                found = self._begin(m, end, stop)
                if found is None:
                    return start
                i = found
                continue
            if name == "end":
                i, args = _arguments(code, m.end(), 1)
                env = args[0].text.strip() if args else ""
                if env in self.open:
                    self.open.remove(env)
                    out.append(f"\\end{{{env}}}")
                continue
            if name in _HOLDERS and depth < 3:
                i, args = _arguments(code, m.end(), 1)
                if not args:
                    out.append("\\" + name)
                    continue
                group = args[0]
                out.append(f"\\{name}{group.bracket}")
                self._walk(group.start + 1, group.end - 1, depth + 1)
                out.append("]" if group.bracket == "[" else "}")
                i = group.end
                continue
            if name in ("vskip", "hskip"):
                length = _LENGTH.match(code, m.end())
                i = length.end() if length else m.end()
                out.append(f"\\{name}{length[0]}" if length else "")
                continue
            if name in _DEFINE:
                target, i = _definition(code, name, m.end())
                if name == "renewcommand":
                    out.append(self.running(target, self.document[start:i], f"\\renewcommand{{\\{target}}}{{") or "")
                elif name in KEPT:  # a length
                    out.append(self.document[start:i])
                continue
            if name in KEPT:
                i = _arguments(code, m.end(), KEPT[name])[0] if KEPT[name] else m.end()
                out.append(self.document[start:i])
                continue
            i, args = _arguments(code, m.end())
            if name == "printAffiliationsAndNotice":  # its argument claims equal contribution
                out.append("\\printAffiliationsAndNotice{}")
            elif (new := self.command(name, self.document, start, i, args)) is not None:
                out.append(new)
            elif name not in ("label", "bibliographystyle", "centering", "par"):
                self.f.left_out.append("\\" + name)
        self._loose(code[i:stop])
        return stop

    def _begin(self, m: re.Match[str], after: int, stop: int) -> int | None:
        """An environment that is no part of the title block; ``None``: the text begins with it."""
        name = _arguments(self.code, m.end(), 1)[1]
        env = name[0].text.strip() if name else ""
        if env.lower() in ("thebibliography", "acks", "acknowledgements"):
            return None
        if env in WRAPPERS:
            end = _arguments(self.code, after)[0]
            self.open.append(env)
            self.out.append(self.document[m.start() : end])
            return end
        self.f.left_out.append(env)
        close = self.end_of(env, after, stop)
        inside = bisect_left(self.parts, after)
        if close is None or (inside < len(self.parts) and self.parts[inside] < close[0]):
            return after  # read on inside
        return close[1]

    def _loose(self, text: str) -> None:
        words = " ".join(re.sub(r"[{}\[\]\\$&~]", " ", text).split())
        if re.search(r"[^\W\d_]{3}", words):
            self.f.left_out.append(f"“{words[:40]}…”" if len(words) > 40 else f"“{words}”")


def _author_style(block: str) -> str:
    """How the class wants its authors, from the commands of the sample's author block."""
    code = view(block)

    def has(*names: str) -> bool:
        return re.search(r"\\(?:" + "|".join(names) + r")(?![A-Za-z@])", code) is not None

    if has("affiliations"):
        return "aaai"
    if has("IEEEauthorblockN"):
        return "ieee"
    if has("institute"):
        return "llncs" if has("inst") else "none"
    if has("cormark"):
        return "cas"
    if has("icmlauthor"):
        return "icml"
    if has("ead") or re.search(r"organization\s*=", code):
        return "elsarticle"
    if has("institution"):
        return "acm"
    if not has("author") or has("affil", "affiliation", "fnm"):
        return "none"
    if has("And", "AND"):  # the class sets everything in one table, with an author beside the other
        return "rows"
    return "article" if has("and") else "names"


def _plain_pieces(block: str) -> Iterable[str]:
    """The names, places and sentences of it: a single word would be found in any paper."""
    text = re.sub(r"\\(?:begin|end)\s*\{[^{}]*\}", " | ", view(block))
    text = re.sub(r"\\(?:and|And|AND|\\|quad|,|inst|thanks|email)(?![A-Za-z])", " | ", text)
    text = re.sub(r"\\(?:[A-Za-z@]+\*?|.)", " ", text)
    for piece in re.split(r"[|,;\n{}\[\]]", re.sub(r"[~$^_&]", " ", text)):
        words = " ".join(piece.split())
        if len(words.replace(" ", "")) >= 8 and "=" not in words and re.search(r"[A-Za-z]{2}.*[ @]|[\u4e00-\u9fff]{3}", words):
            yield words


def convert(
    text: str,
    read: Callable[[str], str | None],
    styles: Mapping[str, str],
    bst: list[str],
    installed: Callable[[str], str | None] = lambda name: None,
) -> Mapped:
    """``text``: a sample that :func:`read_sample` accepts; ``read``: the text of a file it inputs; ``styles``: the
    class and style files of the publisher (name without ending → text); ``bst``: the names of its reference styles;
    ``installed``: the text of a file of TeX Live, ``None`` when it has none."""
    mapper = _Mapper(text, read)
    f = mapper.f
    preamble = mapper.map_preamble()
    front, closing = mapper.map_document()
    notes: list[dict[str, Any]] = []

    def note(code: str, items: Iterable[str] = ()) -> None:
        notes.append({"code": code, "items": list(dict.fromkeys(items))[:30]})

    code = view(text)
    document_class = next(name for name, _, m in _loaded(code) if m[1] == "documentclass").rpartition("/")[2]
    used = in_use(text, styles)
    style = _author_style("\n".join(f.authors))
    if "@@ORANGE_RUNNING@@" in preamble + front:
        preamble, front = (x.replace("@@RUNNING_TITLE@@", "") for x in (preamble, front))
    else:
        preamble, front = (x.replace("@@RUNNING_TITLE@@", "@@ORANGE_RUNNING@@") for x in (preamble, front))
    if f.title is None:
        front = "\\title{@@ORANGE_TITLE@@}\n" + front
    both = preamble + front
    if f.short_title is None and "@@ORANGE_TITLE_OPTION@@" not in both:
        commented = (m[1] for m in re.finditer(r"(?m)^[ \t]*%+[ \t]*\\([A-Za-z]+)[ \t]*\{", text))
        command = "shorttitle" if style == "cas" else next(filter(_SHORT_TITLE.fullmatch, commented), None)
        f.short_title = f"\\{command}{{" if command else None
        if f.short_title is not None and "@@ORANGE_RUNNING@@" not in both:
            preamble, front = (x.replace("{@@ORANGE_TITLE@@}", "{@@ORANGE_TITLE@@}\n@@ORANGE_RUNNING@@") for x in (preamble, front))
    if style == "cas" and f.short_authors is None:
        f.short_authors = "\\shortauthors{"  # the class prints “First Author et al.” without it
    marker = "\\author{@@ORANGE_AUTHORS@@}" if style == "article" else "@@ORANGE_AUTHORS@@"
    if f.authors:
        preamble, front = (x.replace("@@ORANGE_AUTHORS@@", marker) for x in (preamble, front))
    else:
        preamble, front = (x.replace("{@@ORANGE_TITLE@@}", "{@@ORANGE_TITLE@@}\n@@ORANGE_AUTHORS@@") for x in (preamble, front))
    if f.abstract is None:
        front += "\n@@ORANGE_ABSTRACT@@"
    lines = ["@@ORANGE_HEADER@@", preamble.rstrip("\n"), "@@ORANGE_PREAMBLE@@", "\\begin{document}", front.strip("\n")]
    main = "\n".join([*lines, "@@ORANGE_BODY@@", "@@ORANGE_BACKMATTER@@", *([closing] if closing else []), "\\end{document}", ""])

    packages = [name for name, _, _ in _loaded(code)]
    chinese_support = [n for n in (*packages, *(n for t in used.values() for n, _, _ in _loaded(view(t)))) if _CJK.fullmatch(n)]
    chinese = bool(chinese_support)
    bases = {name for source in (code, *(view(t) for t in used.values())) for name, _, m in _loaded(source) if m[1] in ("documentclass", "LoadClass")}
    if bases & _DATED and "\\date" not in f.made_up:
        main = main.replace("\n@@ORANGE_PREAMBLE@@\n", "\n\\date{}\n@@ORANGE_PREAMBLE@@\n")
    if style == "none":
        note("authors_not_mapped")
    if f.keywords is None:
        note("no_place_for_keywords")
    if f.second:
        note("english_title_abstract" if chinese else "second_abstract_empty", f.second)
    if "\\ccsdesc" in f.made_up:
        note("ccs_concepts")
    if f.made_up:
        note("sample_values_removed", f.made_up)
    if f.left_out:
        note("left_out", f.left_out)
    of_tex_live = installed(document_class + ".cls") if document_class not in styles else None
    printed = [view(t) for t in (*used.values(), of_tex_live or "")]
    if asked := _asked_for(mapper, text, printed):
        note("after_first_heading", asked)
    bibliography = _reference_style(text, code, printed)
    if bibliography is None:
        of_class = _STYLE_OF_CLASS.get(document_class, document_class)
        known = of_class in bst or installed(of_class + ".bst") is not None
        bibliography = bst[0] if len(bst) == 1 else of_class if known else "unsrt"
        note("style_unknown", [bibliography])
    environments = [
        name
        for source in (code, *(view(t) for t in used.values()))
        for m in _NEW_ENV.finditer(source)
        if check_environment_name(name := (m[1] or m[2]).strip()) is None and not _of_title_block(name)
    ]
    return Mapped(
        main=main,
        front=Front.model_validate({
            "authors": style,
            "author_option": style == "names" and re.search(r"\\author\s*\[", code) is not None,
            "keywords": f.keywords, "short_title": f.short_title, "short_authors": f.short_authors,
            **({"abstract": f.abstract} if f.abstract is not None else {}),
        }),
        style=bibliography,
        # a class may load fontspec for XeLaTeX only (acmart): what counts is the sample itself
        engine="xelatex" if any(_XELATEX.fullmatch(name) for name in [*packages, *chinese_support]) else "pdflatex",
        languages=["zh-CN", "en"] if chinese else ["en"],
        environments=sorted(set(environments))[:200],
        notes=notes,
        sample_text=_own_words(f.words, printed),
    )  # fmt: skip


#: What stands beside a name in an author command and names nobody: markers, environments, commands, lengths.
_FORMATTING = re.compile(r"@@ORANGE_\w+?@@|\\(?:begin|end)\s*\{[^{}]*\}|\\[A-Za-z@]+|\d\s*(?:pt|em|ex|mm|cm|in|bp|pc|sp)\b")


def without_authors(main: str) -> str:
    """``main.tex`` of a template without what names an author there. It is for a user who wrote the authors into it by
    hand, because Orange cannot fill in the class; :func:`convert` took the same commands out of the sample, so the
    template builds without them (an empty ``\\author{}`` would stop AASTeX). A command in which Orange's marker stands
    is kept: whole when only formatting is beside the marker, else with the marker alone."""
    code, out, done, i = view(main), [], 0, 0
    while (m := _WORD.search(code, i)) is not None:
        name, i = m[1], m.end()
        end, args = _arguments(code, i)
        if name in _DEFINE:
            i = _definition(code, name, i)[1]
        elif name in _SETUP:
            i = end
        else:
            if name == "begin" and args:
                name = args[0].text.strip()
                close = re.compile(r"\\end\s*\{\s*" + re.escape(name) + r"\s*\}").search(code, end)
                end = close.end() if close else i
            names = _AUTHOR.fullmatch(name) or name in ("markboth", "markright")
            if names and re.search(r"[^\W\d_]{2}", _FORMATTING.sub("", code[i:end])):
                kept = ""
                if "@@ORANGE_AUTHORS@@" in code[i:end]:  # the command is the template's own: what Orange writes there needs it
                    kept = f"\\begin{{{name}}}@@ORANGE_AUTHORS@@\\end{{{name}}}" if m[1] == "begin" else f"\\{name}{{@@ORANGE_AUTHORS@@}}"
                out.append(main[done : m.start()] + kept)
                done = i = end
    return "".join(out) + main[done:]


def _own_words(blocks: list[str], printed: list[str]) -> list[str]:
    """The words of the sample's title and authors, without those that a class or style file prints itself (AAAI's
    sample is by the association that the copyright notice names)."""
    of_class = " ".join(" ".join(printed).split()).casefold()
    pieces = dict.fromkeys(piece for block in blocks for piece in _plain_pieces(block))
    return sorted(piece for piece in list(pieces)[:_MOST_PIECES] if piece.casefold() not in of_class)


def sample_lines(files: Mapping[str, str], shown: Callable[[str], bool]) -> list[str]:
    """``line: text`` of ``main.tex`` (``file:line: text`` of another one) that came with the sample and whose words
    are in the PDF (``shown``): the mapping keeps a command of the preamble that it does not know."""
    found = []
    for name, text in files.items():
        lines = text.split("\n")
        for number, line in enumerate(view(text).split("\n"), 1):
            if len(found) < _MOST_LINES and any(shown(piece) for piece in _plain_pieces(line)):
                found.append(f"{'' if name == 'main.tex' else name + ':'}{number}: {' '.join(lines[number - 1].split())[:90]}")
    return found


def _reference_style(text: str, code: str, printed: list[str]) -> str | None:
    """The one the sample uses → that of a style file (``-``) → one in a comment of the sample."""
    setting = re.compile(r"\\bibliographystyle\s*\{\s*([A-Za-z0-9_./-]+)\s*\}")
    found = setting.search(code)
    if found is None:
        if any(setting.search(style) for style in printed):
            return "-"
        found = re.search(r"(?m)^[ \t]*%.*?" + setting.pattern, text)
    return found[1].rpartition("/")[2].removesuffix(".bst") if found is not None else None


def _asked_for(mapper: _Mapper, text: str, printed: list[str]) -> list[str]:
    """Parts behind the first heading of the sample that the venue may want in every paper. ``printed``: the class and
    style files, which may hold the words of a heading (``\\discintname`` in LNCS)."""

    def words(heading: str) -> str:
        command = re.fullmatch(r"\s*\\([A-Za-z@]+)\s*", heading)
        name = re.compile(_DEFINES + (command[1] if command else "") + r"\s*\}?\s*\{([^{}]*)\}")
        found = next((m for source in printed if (m := name.search(source))), None) if command else None
        return " ".join((found[1] if found else heading).split()).rstrip(".")[:60]

    rest = mapper.code[mapper.after :]
    found = [words(m[1]) for m in re.finditer(r"\\(?:chapter|(?:sub)*section|paragraph)\*?\s*\{([^{}]*)\}", rest)]
    found += [m[1].strip() for m in re.finditer(r"\\begin\s*\{([^{}]+)\}", mapper.code)]
    found += [(m[1] or m[2]).strip() for m in _INPUT.finditer(view(text))]
    return [name for name in found if _ASKED_FOR.search(name)]


def class_values(main: str, classes: Iterable[str], shown: Callable[[str], bool]) -> list[str]:
    """``\\acmConference (Conference'17 / July 2017)``: made-up values that a class gives itself where ``main.tex`` says
    nothing and whose words are in the PDF (``shown``). ``classes``: the text of the class and style files."""
    said = set(_WORD.findall(view(main)))
    found: dict[str, str] = {}
    for code in map(view, classes):
        for m in re.finditer(r"(?m)^[ \t]*\\([A-Za-z]+)(?=[ \t]*[\[{])", code):
            if m[1] in _MADE_UP - said and m[1] not in found:
                values = dict.fromkeys(" ".join(group.text.split()) for group in _arguments(code, m.end())[1])
                if values := [v for v in values if "\\" not in v and shown(v)]:
                    found[m[1]] = f"\\{m[1]} ({' / '.join(values)})"
    return list(found.values())


def _stage(options: str | None) -> bool:
    return any(_STAGE.match(option.strip()) for option in (options or "").split(","))


def switches(main: str, styles: Mapping[str, str]) -> list[str]:
    """``line: text`` of ``main.tex`` where the sample switches between the version for the reviewers and the final
    one: a command without arguments that a style file of the kit defines, the options of its own package, a class option.
    ``styles``: as for :func:`convert`."""
    used = in_use(main, styles)
    defined = {
        m[1]
        for style in used.values()
        for m in re.finditer(_DEFINES + r"([A-Za-z]+)", view(style))
    }
    found = []
    for number, line in enumerate(main.partition("\\begin{document}")[0].splitlines(), 1):
        comment = re.match(r"\s*%[%\s]*(?=\\)", line)
        rest = line[comment.end() :] if comment else line.strip()
        alone = re.match(r"\\([A-Za-z]+)\s*(?:%.*)?$", rest)
        loads = _LOADS.match(rest)
        if (
            (alone is not None and alone[1] in defined and (comment is not None or _STAGE.fullmatch(alone[1]) is not None))
            or (loads is not None and loads[1] == "usepackage" and (comment is not None or _stage(loads[2])) and any(n.strip() in used for n in loads[3].split(",")))
            or (loads is not None and loads[1] == "documentclass" and _stage(loads[2]))
        ):
            found.append(f"{number}: {' '.join(line.split())[:90]}")
    return found
