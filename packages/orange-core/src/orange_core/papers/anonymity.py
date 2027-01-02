"""Whether a paper for reviewers who must not know the authors shows who they are
(``docs/dev/WRITING.md`` §6c).

:class:`Names` says whether the next PDF prints the authors. When it does not, TeX is never given their names;
:func:`check` then looks at the finished build in two passes and returns places
(:class:`~orange_core.papers.model.NamePlace`), which hold no word of the paper and no name:

* the **sources** that are printed, so that a place has a file and a line: names in the usual orders, e-mail
  addresses, ORCIDs and links;
* the **PDF** as a net below them: its text, its links and its properties, those of its figures too. It finds a
  name that comes from a macro, a figure or the template. What the sources explain is left out. The reference list
  is not searched: citing one's own work is allowed, and in "F. Li, Y. Wu" nobody is called Li, Y.

Two Chinese characters (方程), or one Latin word, are often no name: all places of such a word are one place, so the
user says once that it is a word.

Not found, and said so in the guides: a family name alone ("Lovelace showed") or without its "van der", a name inside a pixel picture,
another spelling of the name (李伟 as Wei Li) and sentences such as "our earlier work [3]".
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import posixpath
import re
import unicodedata
from bisect import bisect_right
from collections import Counter
from collections.abc import Container, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import takewhile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from orange_core.literature.bibtex import unescape_latex
from orange_core.papers.cjk import CJK_RE
from orange_core.papers.model import NamePlace, PaperAuthor
from orange_core.papers.review import fold as _fold
from orange_core.papers.texscan import code_view, control_words, printed_text, read_group, regions, skip_space

if TYPE_CHECKING:
    from orange_core.papers.build import Prepared

__all__ = ["BLOCKING", "Names", "Person", "SourceText", "check", "thanks", "whole_names", "words_at"]

#: Places that keep a paper from being ready to submit, in the order in which they are shown; the others are hints.
BLOCKING = ("name_in_text", "email_in_text", "orcid_in_text", "name_on_page", "name_in_metadata", "name_alone")


@dataclass(frozen=True)
class Names:
    """The author names of a paper: what its ``paper.toml`` says and what its venue wants."""

    setting: Literal["auto", "print", "omit"] = "auto"
    blind: bool = False
    """The profile of the venue says that the reviewers do not see who the authors are."""

    @property
    def omit(self) -> bool:
        return self.setting == "omit" or (self.setting == "auto" and self.blind)


def thanks(section: str) -> bool:
    """Whether a section of ``paper.toml`` is the acknowledgements (``acknowledgments``, ``acknowledgement`` …), which
    are left out with the names."""
    return section.startswith("acknowledg")


# ---- texts as they are searched

def _squash(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


def _letters(text: str) -> str:
    return "".join(c for c in text if c.isalpha())


# The end of a sentence; not behind a single letter, the initial of a name.
_END_RE = re.compile(r"(?<!\b[a-z])\.['\")\]]*\s+|[!?]['\")\]]*\s+|。|\n\n")


class _Text:
    """Lines (``None``: an empty one, which ends a paragraph) joined to one text that knows the line or page of each
    character. A word that is broken at a line end is one again."""

    def __init__(self, lines: Iterable[tuple[int, str | None]]) -> None:
        parts: list[str] = []
        shown: list[str] = []  # the same letters as they are written
        self._starts: list[int] = []
        self._numbers: list[int] = []
        size = 0
        for number, line in lines:
            words, written = " ".join(_fold(line or "").split()), " ".join((line or "").split())
            if line is not None and not words:
                continue
            if parts and words[:1].isalpha() and parts[-1].endswith("-"):
                parts[-1], shown[-1] = parts[-1][:-1], shown[-1][:-1]
                size -= 1
            elif parts:
                parts.append("\n")
                shown.append(" ")
                size += 1
            self._starts.append(size)
            self._numbers.append(number)
            parts.append(words)
            shown.append(written if len(written) == len(words) else words)
            size += len(words)
        self.text, self.shown = "".join(parts), "".join(shown)

    def number(self, at: int) -> int:
        return self._numbers[max(0, bisect_right(self._starts, at) - 1)]

    @cached_property
    def _ends(self) -> list[int]:
        return [0, *(m.end() for m in _END_RE.finditer(self.text)), len(self.text)]

    def sentence(self, start: int, end: int, *, reach: int = 1_000_000) -> str:
        """The whole sentence around a place, at most ``reach`` characters of it on each side."""
        first, last = self._ends[bisect_right(self._ends, start) - 1], next(e for e in self._ends if e >= end)
        return self.text[max(first, start - reach) : min(last, end + reach)]

    def words(self, start: int, end: int) -> str:
        """A place with a few words around it, as they are written."""
        first, last = max(0, start - 30), min(len(self.shown), end + 30)
        before, after = self.shown[first:start], self.shown[end:last]
        before = "…" + before.partition(" ")[2] if first and " " in before else before
        after = after.rpartition(" ")[0] + "…" if last < len(self.shown) and " " in after else after
        return " ".join(f"{before}{self.shown[start:end]}{after}".split())

    def beside(self, start: int, end: int) -> tuple[str, str]:
        """Up to eight letters on each side: whether two texts hold the same words there (the number that a ``\\ref``
        prints is not in the source)."""
        return _letters(self.text[max(0, start - 40) : start])[-8:], _letters(self.text[end : end + 40])[:8]


_CITE_RE = re.compile(r"\[@[^\]]*\]")
_COMMAND_RE = re.compile(r"\\[A-Za-z@]+\*?")
# what a command leaves behind: braces, where a figure may stand (``[t]``), options without words
_LEFT_RE = re.compile(r"\[[\s!Hhtbp]*\]|[{}~]")
# ``\begin{tabular}{ll}``: the columns are not printed, the name of a theorem in ``[…]`` is (group 1)
_ENVIRONMENT_RE = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}((?:\[[^\]]*\])?)(?:\{(?:[^{}]|\{[^{}]*\})*\})*")
# a hyphen or a ligature that may break (group 1); spaces and line breaks: ``A.\,Lovelace``
_SPACE_RE = re.compile(r"\\([-/])|\\[\\,;: ]")
# A line that is no part of the sentence before it, and one that ends by itself (group 1).
_BLOCK_RE = re.compile(r"\s*\\(?:(chapter|(?:sub)*(?:section|paragraph)|begin|end)\b|item\b|caption\b)")


class SourceText(_Text):
    """The printed words of LaTeX source, by line."""

    def __init__(self, text: str) -> None:
        def lines() -> Iterator[tuple[int, str | None]]:
            for number, (line, written) in enumerate(zip(printed_text(text).split("\n"), text.split("\n"), strict=True), 1):
                block = _BLOCK_RE.match(written)
                if block:
                    yield number, None
                line = _ENVIRONMENT_RE.sub(r" \1 ", _CITE_RE.sub(" ", line))
                words = unescape_latex(_SPACE_RE.sub(lambda m: "" if m[1] else " ", line).replace("}{", "} {"))
                yield number, _LEFT_RE.sub(" ", _COMMAND_RE.sub(" ", words)) if written.strip() else None
                if block and block[1]:
                    yield number, None

        super().__init__(lines())


# ---- the authors


@dataclass(frozen=True)
class Hit:
    kind: str
    """``name``, ``email``, ``orcid``."""
    author: int
    start: int
    end: int
    sure: bool = True
    word: bool = False
    """It is often an ordinary word: two Chinese characters, or one Latin word."""


_TITLES = frozenset({"dr", "prof", "professor", "mr", "mrs", "ms"})
_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "phd", "md", "msc", "bsc", "dphil", "mba", "esq"})
_PARTICLES = frozenset("van der den de la von zu zum zur del della di da do dos das du ter ten te le".split())
_BETWEEN = r"(?:\s+|(?<=\.)\s*)"  # two words of a name; "A.B. Lovelace" has no space
_BESIDE = ("作者", "与", "和", "及")


def _is(words: Container[str], word: str) -> bool:
    return word.replace(".", "").casefold() in words


def _parts(name: str) -> tuple[list[str], list[str]]:
    """Given names and family name (with "van der" and the like) of a name in Latin letters, folded, without marks
    ("Ada Lovelace*"), titles, suffixes and degrees ("Robert King, Jr.", "Dr. Ada Lovelace, MD")."""
    name = "".join(" " if c in "*†‡§¶" or unicodedata.category(c)[0] == "S" else c for c in name)
    words, *rest = [part.split() for part in name.split(",") if part.strip()] or [[]]
    given = [part for part in rest if not all(_is(_SUFFIXES, word) for word in part)]
    if not given and len(words) == 1:  # "Hossain, Md": then it is the given name
        given = rest[:1]
    while len(words) > 2 and _is(_TITLES, words[0]):
        words.pop(0)
    while len(words) > (1 if given else 2) and _is(_SUFFIXES, words[-1]):
        words.pop()
    if given:
        return _fold(" ".join(given[0])).split(), _fold(" ".join(words)).split()
    first = next((i for i, word in enumerate(words) if i and word[0].islower()), len(words) - 1)
    return _fold(" ".join(words[:first])).split(), _fold(" ".join(words[first:])).split()


def _word(word: str) -> str:
    return r"[\s-]*".join(re.escape(part) for part in word.split("-") if part)


def _given(word: str) -> str:
    """A given name or its initials: ``jean-pierre``, ``j.-p.``"""
    return f"(?:{_word(word)}|" + r"[\s-]*".join(re.escape(part[0]) + r"\." for part in word.split("-") if part) + ")"


def _forms(given: Sequence[str], family: Sequence[str]) -> str:
    """The pattern of a name in Latin letters (:func:`_parts`) in the usual orders."""
    last = r"\s+".join(map(_word, family))
    if not given:
        return rf"(?<![a-z0-9]){last}(?![a-z])"
    first = "".join(_given(w) if not i else f"(?:{_BETWEEN}{_given(w)})?" for i, w in enumerate(given))
    if len(given) > 1 and len(given[0].rstrip(".")) == 1:  # "J. Robert Oppenheimer" as Robert Oppenheimer
        first = f"(?:{first}|{_word(given[1])})"
    first += rf"(?:{_BETWEEN}[a-z]\.)?"  # "Ada B. Lovelace"
    alone = r"(?<!\b[a-z]\.\s)"  # not across two people: "F. Li, Y. Wu"
    forms = [f"{first}{_BETWEEN}{last}", f"{alone}{last},?\\s+{first}"]
    lead = list(takewhile(_PARTICLES.__contains__, family[:-1]))
    if lead:  # "Berg, J. van der"
        rest = r"\s+".join(map(_word, family[len(lead) :]))
        forms.append(f"{alone}{rest},?\\s+{first}\\s+" + r"\s+".join(lead))
    return rf"(?<![a-z0-9])(?:{'|'.join(forms)})(?![a-z])"


def _apart(char: str) -> bool:
    return not char or char.isspace() or unicodedata.category(char)[0] in "PZS"


def _latin(name: str) -> tuple[list[str], list[str]]:
    words = CJK_RE.sub(" ", name)
    return _parts(words) if _letters(words) else ([], [])


def whole_names(name: str) -> list[str]:
    """The parts of an entry that may each be a whole name: both of "Ada Lovelace, Example University" and of
    "李雷，某某大学", none of "Lovelace, Ada"."""
    parts = [part.strip() for part in re.split(r"[,，;；、&]|\band\b", name)]

    def whole(part: str) -> bool:
        latin = _latin(part)
        return len(CJK_RE.findall(part)) > 1 or (not part[:1].islower() and all(len(_letters("".join(words))) > 1 for words in latin))

    return [part for part in parts if whole(part)] if len(parts) > 1 else []


class Person:
    """An author as the texts are searched for them (``number``: the place in ``paper.toml``, from 1)."""

    def __init__(self, number: int, author: PaperAuthor) -> None:
        name = unicodedata.normalize("NFKC", author.name)
        # without what stands in brackets: "Robert (Bob) Smith", "李伟（通讯作者）"; but "Li Wei (李伟)"
        plain = re.sub(r"\([^)]*\)", " ", name)
        self.chinese = _fold("".join(CJK_RE.findall(plain) or CJK_RE.findall(name)))
        given, family = _latin(plain)
        self.number = number
        self.name = self.chinese or " ".join([*given, *family])
        self.one_word = bool(family) and not given
        parts = whole_names(plain)
        chinese = [self.chinese, *(_fold("".join(CJK_RE.findall(part))) for part in parts)]
        latin = [(given, family), *map(_latin, parts)]
        self.plain = {p for p in (_squash(_fold(name)), *chinese, *(_squash("".join([*g, *f])) for g, f in latin)) if len(p) > 1}
        patterns = [("name", r"[\s·•]*".join(map(re.escape, c))) for c in chinese if len(c) > 1]
        patterns += [("name", _forms(g, f)) for g, f in latin if f]
        if author.email:
            patterns.append(("email", r"(?<![\w.+-])" + re.escape(_fold(author.email)) + r"(?![\w-])"))
        if author.orcid:
            patterns.append(("orcid", r"[\s-]*".join(_fold(author.orcid).split("-"))))
        self._patterns = [(kind, re.compile(pattern)) for kind, pattern in dict.fromkeys(patterns)]

    def hits(self, text: str) -> list[Hit]:
        """Where ``text`` (folded) names the author; a name that is part of the e-mail address does not count twice."""
        found = [self._hit(kind, text, m) for kind, pattern in self._patterns for m in pattern.finditer(text)]
        mails = [h for h in found if h.kind == "email"]
        return [h for h in found if h.kind != "name" or not any(h.start < m.end and m.start < h.end for m in mails)]

    def _hit(self, kind: str, text: str, match: re.Match[str]) -> Hit:
        """Two Chinese characters are the name only where they stand alone (高峰、李雷, not 高峰流量), and may be a word
        even there. One Latin word never is for sure."""
        sure, word = True, False
        if kind == "name" and CJK_RE.match(match[0]):
            before, after = text[max(0, match.start() - 2) : match.start()], text[match.end() : match.end() + 2]
            word = len(_letters(match[0])) == 2
            sure = not word or ((_apart(before[-1:]) or before.endswith(_BESIDE)) and (_apart(after[:1]) or after.startswith(_BESIDE)))
        elif kind == "name":
            sure, word = not self.one_word, self.one_word
        return Hit(kind, self.number, match.start(), match.end(), sure, word)


# ---- links

_SITES = ("github.com", "github.io", "githubusercontent.com", "gitlab.com", "gitlab.io", "bitbucket.org", "huggingface.co", "hf.co", "orcid.org")


def _site(url: str) -> tuple[bool, str | None]:
    """Whether a link may lead to a person: an account on a well-known site (its name), or a page like ``/~ada``."""
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False, None
    site = next((s for s in _SITES if host == s or host.endswith("." + s)), None)
    if host.startswith("scholar.google."):
        site = "scholar.google.com"
    return site is not None or parts.path.startswith("/~"), site


def _bare(url: str) -> str:
    return re.sub(r"[\\\s{}]|https?://", "", url).casefold().rstrip("/")


# ---- the check


class _Places:
    def __init__(self, people: Sequence[Person]) -> None:
        self.people = people
        self.found: dict[str, NamePlace] = {}
        self.count: Counter[str] = Counter()

    def add(self, code: str, *what: str | None, **at: Any) -> str:
        """``what``: the words that make it this place, which go into the hash only. → the hash"""
        digest = hashlib.sha256("\0".join((code, *("".join((w or "pdf").split()) for w in what))).encode()).hexdigest()
        self.count[digest] += 1
        self.found.setdefault(digest, NamePlace(code=code, hash=digest, **at))
        return digest

    def sorted(self) -> list[NamePlace]:
        """Those that block first; one that stands for all places of a word says how many there are."""
        order = {code: n for n, code in enumerate(BLOCKING)}
        counted = (
            place.model_copy(update={"count": self.count[place.hash]}) if place.code in ("name_alone", "name_maybe") else place
            for place in self.found.values()
        )
        return sorted(counted, key=lambda place: order.get(place.code, len(order)))

    def hits(self, text: str) -> list[Hit]:
        return [hit for person in self.people for hit in person.hits(text)]

    def hit(self, hit: Hit, sentence: str, file: str | None = None, **at: Any) -> str:
        """An author who is named in the sources (``file``) or only in the PDF. → the hash of the place"""
        name = self.people[hit.author - 1].name
        if hit.word:
            return self.add("name_alone" if hit.sure else "name_maybe", "text" if file else None, name, file=file, author=hit.author, **at)
        code = "name_on_page" if hit.kind == "name" and not file else f"{hit.kind}_in_text"
        return self.add(code, file, name, sentence, file=file, author=hit.author, **at)

    def named(self, text: _Text, file: str) -> list[tuple[str, Hit]]:
        """Each place where a source names an author, with its hash, in the order of the text: two in one sentence are two."""
        found: list[tuple[str, Hit]] = []
        ends: dict[int, int] = {}
        before: Counter[tuple[int, str]] = Counter()
        for hit in sorted(self.hits(text.text), key=lambda hit: (hit.start, -hit.end)):
            if hit.start < ends.get(hit.author, 0):  # the same place in another form of the name
                continue
            ends[hit.author] = hit.end
            sentence = text.sentence(hit.start, hit.end)
            nth = before[hit.author, sentence]
            before[hit.author, sentence] += 1
            found.append((self.hit(hit, sentence + (f"\0{nth}" if nth else ""), file, line=text.number(hit.start)), hit))
        return found

    def link(self, url: str, file: str | None = None, *, known: Sequence[Hit] = (), **at: Any) -> None:
        """``known``: what the line of the link shows already."""
        url = url.replace("\\", "").strip("{} ")
        text = _fold(url)
        hits = [hit for hit in self.hits(text) if hit.kind != "name"]
        for hit in hits:
            if (hit.kind, hit.author) not in {(k.kind, k.author) for k in known}:
                self.hit(hit, text, file, **at)
        person, site = _site(url)
        named = any(len(plain) > 5 and plain in _squash(text) for p in self.people for plain in p.plain)
        if not hits and (person or named):
            self.add("link_may_identify", file, text, file=file, host=site, **at)


_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{\s*([^{}]+?)\s*\}")
_THANKS_RE = re.compile(r"\\(?:(?:sub)*(?:section|paragraph)\*?|textbf|begin)\s*\{\s*(?:acknowledg|acks\b|致[\s~]*谢|鸣谢)", re.IGNORECASE)


def _printed(prepared: Prepared) -> list[str]:
    """The section files that TeX reads. The acknowledgements are not among them, unless another file reads theirs."""
    found: set[str] = set()
    texts = [prepared.generated["main.tex"]]
    while texts:
        for path in _INPUT_RE.findall(code_view(texts.pop())):
            rel = posixpath.normpath(path.removesuffix(".tex") + ".tex")
            if rel in prepared.sources and rel not in found:
                found.add(rel)
                texts.append(prepared.sources[rel])
    return [rel for rel in prepared.sources if rel in found]


def _sources(prepared: Prepared) -> Iterator[tuple[str, int | None, str]]:
    """``(file, line, text)`` of what is printed. ``line``: of a setting in ``paper.toml``; ``None`` for a section, whose
    text has its own."""
    toml, statement = prepared.toml, prepared.disclosure.text if prepared.disclosure.include else None
    for rel in _printed(prepared):
        yield rel, None, prepared.sources[rel]
    settings = ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        settings = (prepared.paper_dir / "paper.toml").read_text("utf-8")
    # the keywords as one text, as they are printed: each has words beside it
    for key, value in (("title", toml.title), ("short_title", toml.format.short_title), ("keywords", ", ".join(toml.keywords)), ("statement", statement)):
        at = re.search(rf"(?m)^[ \t]*{key}[ \t]*=", settings)
        if value:
            yield "paper.toml", settings.count("\n", 0, at.start()) + 1 if at else 1, value


def check(prepared: Prepared, pdf: bytes, pages_of_references: Container[int]) -> tuple[bool | None, list[NamePlace]]:
    """``(whether an author stands on the title page, the places)`` of a successful build; places only when the names
    are left out: those that block first."""
    from orange_core.papers.visible import extract_visible_text

    people = [Person(n, author) for n, author in enumerate(prepared.toml.authors, 1)]
    if not people:
        return None, []
    lines = extract_visible_text(
        pdf if prepared.omit_names else _first_pages(pdf), include_hidden=prepared.omit_names, samples=False
    ).lines()  # fmt: skip
    shown = _on_the_title_page(prepared, people, [line for page, line in lines if page <= 2])
    if not prepared.omit_names:
        return shown, []
    places = _Places(people)
    explained: dict[tuple[str, int], list[tuple[str, str]]] = {}
    links: set[str] = set()
    for rel, setting, source in _sources(prepared):
        text = SourceText(source) if setting is None else _Text([(setting, source)])
        file = f"{prepared.rel_dir}/{rel}"
        by_line: dict[int, list[Hit]] = {}
        for hit in places.hits(text.text):
            by_line.setdefault(text.number(hit.start), []).append(hit)
            explained.setdefault((hit.kind, hit.author), []).append(text.beside(hit.start, hit.end))
        places.named(text, file)
        if setting is not None:
            continue
        for region in regions(source):
            if region.kind == "url":
                url, line = source[region.start : region.end], source.count("\n", 0, region.start) + 1
                links.add(_bare(url))
                places.link(url, file, known=by_line.get(line, ()), line=line)
        heading = _THANKS_RE.search(code_view(source))
        if heading or thanks(posixpath.basename(rel)):
            places.add("thanks_printed", file, file=file, line=source.count("\n", 0, heading.start()) + 1 if heading else 1)

    def is_explained(text: _Text, hit: Hit) -> bool:
        left, right = text.beside(hit.start, hit.end)
        return any(
            _ends_alike(before, left) or _ends_alike(after[::-1], right[::-1])
            for before, after in explained.get((hit.kind, hit.author), ())
        )

    text = _Text(enumerate(line for _, line in lines))
    references = _reference_list(prepared, lines, pages_of_references)
    for hit in places.hits(text.text):
        line = text.number(hit.start)
        if line not in references and not is_explained(text, hit):
            # not the whole sentence: the words of a figure or a page head have no end
            places.hit(hit, text.sentence(hit.start, hit.end, reach=60), page=lines[line][0])
    cited = _bare(prepared.generated.get("library.bib", ""))
    for page, url in _links(pdf):
        if _bare(url) not in links and _bare(url) not in cited:
            places.link(url, page=page)
    for file, value in _properties(prepared, pdf):
        text = _Text([(1, value)])
        for hit in places.hits(text.text):
            if hit.sure and not is_explained(text, hit):
                places.add("name_in_metadata", file, people[hit.author - 1].name, text.text, file=file, author=hit.author)
    return shown, places.sorted()


def words_at(authors: Sequence[PaperAuthor], file: str, source: str) -> dict[str, str]:
    """The words around each place where this section names an author, by the hash of the place: two in one line are told
    apart by them. They are read again whenever they are shown, and never recorded."""
    places, text, found = _Places([Person(n, author) for n, author in enumerate(authors, 1)]), SourceText(source), {}
    for digest, hit in places.named(text, file):
        found.setdefault(digest, text.words(hit.start, hit.end))
    return found


def _ends_alike(a: str, b: str) -> bool:
    size = min(len(a), len(b))
    return size > 2 and a[-size:] == b[-size:]


def _heading(prepared: Prepared, names: Sequence[str]) -> str:
    """The first heading in the first of these sections, as letters and digits."""
    first = next((name for name in names if name != "abstract" and not thanks(name)), "")
    source = prepared.sources.get(f"sections/{first}.tex", "")
    for offset, name in control_words(source):
        group = read_group(source, skip_space(source, offset + 1 + len(name))) if name in ("section", "chapter") else None
        if group is not None:
            return _squash(SourceText(group[0]).text)
    return ""


def _is_heading(line: str, heading: str) -> bool:
    """With its own number before it, and the line number of a review version behind it."""
    return bool(heading) and heading in line and len(line) <= len(heading) + 9


# The heading of the reference list, alone on its line ("7 References").
_REFERENCES_RE = re.compile(r"references(?:andnotes|cited)?|bibliography|literature(?:cited)?|参考文献")
_APPENDIX_RE = re.compile(r"(?:appendix|附录)[a-z]?")


def _reference_list(prepared: Prepared, lines: Sequence[tuple[int, str]], pages: Container[int]) -> range:
    """Which lines of the PDF are the reference list: from its heading (when none is known, from the top of its first
    page) to the appendix."""
    words = {n: _squash(_fold(line)) for n, (page, line) in enumerate(lines) if page in pages}
    if not prepared.library or not words:
        return range(0)
    start = next((n for n, line in words.items() if _REFERENCES_RE.fullmatch(_letters(line))), min(words))
    appendix = _heading(prepared, prepared.toml.appendix)
    ends = (n for n, line in words.items() if n > start and appendix and (_is_heading(line, appendix) or _APPENDIX_RE.fullmatch(_letters(line))))
    return range(start, next(ends, max(words) + 1))


def _on_the_title_page(prepared: Prepared, people: Sequence[Person], lines: Sequence[str]) -> bool | None:
    """Whether the PDF names an author before its first section. ``None``: its text cannot be read well enough to
    say no (not even the title is found)."""
    heading, title = _heading(prepared, prepared.toml.sections), _letters(_fold(prepared.toml.title))
    page = [_squash(_fold(line)) for line in lines]
    # behind the title, whose last line may be "An Introduction"
    start = next((n for n in range(1, len(page) + 1) if title in _letters("".join(page[:n]))), 0)
    end = next((n for n, line in enumerate(page) if n >= start and _is_heading(line, heading)), len(page))
    text = "".join(page[:end])
    if any(plain in text for person in people for plain in person.plain):
        return True
    return False if _squash(_fold(prepared.toml.title))[:24] in text else None


def _first_pages(pdf: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(pdf)).pages[:2]:
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _links(pdf: bytes) -> Iterator[tuple[int, str]]:
    from pypdf import PdfReader

    for number, page in enumerate(PdfReader(io.BytesIO(pdf)).pages, 1):
        for reference in page.get("/Annots") or ():
            action = reference.get_object().get("/A")
            uri = action.get_object().get("/URI") if action is not None else None
            if uri is not None:
                yield number, str(uri)


#: What a PDF says beside its pages: of itself, its pages and its pictures (``/Metadata``), of the program that drew a
#: figure (``/PieceInfo``, Illustrator). (Of a figure that pdfTeX took in it would say more, but for
#: :data:`~orange_core.papers.build.NO_FIGURE_INFO`.)
_BESIDE_THE_PAGES = frozenset({"/Info", "/Metadata", "/PieceInfo"})
_MAX_HIDDEN = 1_000_000


def _hidden(data: bytes) -> Iterator[str]:
    """The texts at :data:`_BESIDE_THE_PAGES`, wherever they stand in the PDF, and the names of its layers."""
    from pypdf import PdfReader
    from pypdf.generic import (
        ArrayObject,
        ByteStringObject,
        DictionaryObject,
        IndirectObject,
        StreamObject,
        TextStringObject,
    )

    trailer = PdfReader(io.BytesIO(data)).trailer
    todo: list[tuple[Any, bool]] = [(trailer.raw_get(key), key == "/Info") for key in ("/Root", "/Info") if key in trailer]
    seen: set[tuple[int, bool]] = set()
    while todo:
        value, hidden = todo.pop()
        if isinstance(value, IndirectObject):
            if (value.idnum, hidden) in seen:
                continue
            seen.add((value.idnum, hidden))
            value = value.get_object()
        if isinstance(value, DictionaryObject):
            layer = value.get("/Type") == "/OCG"
            todo += [(child, hidden or key in _BESIDE_THE_PAGES or (layer and key == "/Name")) for key, child in value.items()]
            if hidden and isinstance(value, StreamObject):
                with contextlib.suppress(Exception):  # private data in a form of its own
                    yield value.get_data()[:_MAX_HIDDEN].decode("utf-8", "replace")
        elif isinstance(value, ArrayObject):
            todo += [(child, hidden) for child in value]
        elif hidden and isinstance(value, TextStringObject | ByteStringObject):
            yield value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _figure_file(prepared: Prepared, written: str) -> str:
    """The file of a figure in the project: the paper's own ``figures/`` or ``results/figures/``."""
    project = prepared.paper_dir.resolve().parents[len(PurePosixPath(prepared.rel_dir).parts) - 1]
    with contextlib.suppress(KeyError, ValueError):
        return prepared.sanitize.graphics[written].relative_to(project).as_posix()
    return f"{prepared.rel_dir}/{written}"


def _properties(prepared: Prepared, pdf: bytes) -> Iterator[tuple[str | None, str]]:
    """``(figure, text)`` of what the PDF and the figures in it say about themselves: what TeX took over of a figure, not
    what only its file holds. Every engine keeps the head of a JPEG picture (camera, author, comment; Windows writes them
    as UTF-16)."""
    own: dict[str, Container[str]] = {}
    for written, data in prepared.figure_data.items():
        if written.lower().endswith(".pdf"):
            with contextlib.suppress(Exception):  # then the place names the PDF, not the figure
                own[written] = set(_hidden(data))
    for value in dict.fromkeys(_hidden(pdf)):
        figure = next((w for w, texts in own.items() if value in texts), None)
        raw = value.encode("utf-8", "replace")
        figure = figure or next((w for w, data in prepared.figure_data.items() if len(raw) > 99 and raw in data), None)  # the XMP of a PNG
        yield _figure_file(prepared, figure) if figure else None, re.sub(r"<[^>]*>", " ", value)
    for written, data in prepared.figure_data.items():
        if written.lower().endswith((".jpg", ".jpeg")):
            head = data[: max(0, data.find(b"\xff\xda"))]  # the picture itself begins there
            for text in (head.decode("utf-8", "ignore"), head.decode("utf-16-le", "ignore"), head[1:].decode("utf-16-le", "ignore")):
                yield _figure_file(prepared, written), re.sub(r"[^\w.,@ -]+", " ", text)
