"""Whether a paper for reviewers who must not know the authors shows who they are
(``docs/dev/WRITING.md`` §6c).

:class:`Names` says whether the next PDF prints the authors. When it does not, TeX is never given their names;
:func:`check` then looks at the finished build in two passes and returns places
(:class:`~orange_core.papers.model.NamePlace`), which hold no word of the paper and no name:

* the **sources** that are printed, so that a place has a file and a line: names in the usual orders, e-mail
  addresses, ORCIDs and links;
* the **PDF** as a net below them: its text, its links and its properties, those of its figures too. It finds a
  name that comes from a macro, a figure or the template. What the sources explain is left out, and so is a name
  in the reference list whose owner wrote a cited work: citing one's own work is allowed.

Not found, and said so in the guides: a family name alone ("Lovelace showed"), a name inside a pixel picture,
another spelling of the name (李伟 as Wei Li) and sentences such as "our earlier work [3]".
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from orange_core.literature.bibtex import unescape_latex
from orange_core.papers.cjk import CJK_RE
from orange_core.papers.model import NamePlace, PaperAuthor
from orange_core.papers.review import _norm
from orange_core.papers.texscan import control_words, printed_text, read_group, regions, skip_space

if TYPE_CHECKING:
    from orange_core.papers.build import Prepared

__all__ = ["BLOCKING", "Names", "Person", "SourceText", "check"]

#: Places that keep a paper from being ready to submit, in the order in which they are shown; the others are hints.
BLOCKING = ("name_in_text", "email_in_text", "orcid_in_text", "name_on_page", "name_in_metadata")


@dataclass(frozen=True)
class Names:
    """The author names of a paper: what its ``paper.toml`` says and what its venue wants."""

    setting: Literal["auto", "print", "omit"] = "auto"
    blind: bool = False
    """The profile of the venue says that the reviewers do not see who the authors are."""

    @property
    def omit(self) -> bool:
        return self.setting == "omit" or (self.setting == "auto" and self.blind)


# ---- texts as they are searched

# An accent that TeX sets as a character of its own: ``J¨org`` in the text of a PDF with OT1 fonts.
_LOOSE = {ord(c): None for c in "`´¨ˆ˜¯˘˙¸˚ˇ"} | {ord("ı"): "i"}


def _fold(text: str) -> str:
    """Without case, accents, ligatures and typographic forms."""
    bare = unicodedata.normalize("NFD", _norm(text.translate(_LOOSE)))
    return unicodedata.normalize("NFC", "".join(c for c in bare if unicodedata.category(c) != "Mn"))


def _squash(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


# The end of a sentence; not behind a single letter, the initial of a name.
_END_RE = re.compile(r"(?<!\b[a-z])\.['\")\]]*\s+|[!?]['\")\]]*\s+|。|\n\n")


class _Text:
    """Lines (``None``: an empty one, which ends a paragraph) joined to one text that knows the line or page of each
    character. A word that is broken at a line end is one again."""

    def __init__(self, lines: Iterable[tuple[int, str | None]]) -> None:
        parts: list[str] = []
        self._starts: list[int] = []
        self._numbers: list[int] = []
        size = 0
        for number, line in lines:
            words = " ".join(_fold(line or "").split())
            if line is not None and not words:
                continue
            if parts and words[:1].isalpha() and parts[-1].endswith("-"):
                parts[-1] = parts[-1][:-1]
                size -= 1
            elif parts:
                parts.append("\n")
                size += 1
            self._starts.append(size)
            self._numbers.append(number)
            parts.append(words)
            size += len(words)
        self.text = "".join(parts)

    def number(self, at: int) -> int:
        return self._numbers[max(0, bisect_right(self._starts, at) - 1)]

    @cached_property
    def _ends(self) -> list[int]:
        return [0, *(m.end() for m in _END_RE.finditer(self.text)), len(self.text)]

    def sentence(self, start: int, end: int, *, reach: int = 1_000_000) -> str:
        """The whole sentence around a place, at most ``reach`` characters of it on each side."""
        first, last = self._ends[bisect_right(self._ends, start) - 1], next(e for e in self._ends if e >= end)
        return self.text[max(first, start - reach) : min(last, end + reach)]

    def beside(self, start: int, end: int) -> tuple[str, str]:
        """Up to eight letters and digits on each side: whether two texts hold the same words there."""
        return _squash(self.text[max(0, start - 40) : start])[-8:], _squash(self.text[end : end + 40])[:8]


_CITE_RE = re.compile(r"\[@[^\]]*\]")
_COMMAND_RE = re.compile(r"\\[A-Za-z@]+\*?")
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
                words = unescape_latex(_CITE_RE.sub(" ", line).replace("}{", "} {").replace("\\ ", " "))
                yield number, re.sub(r"[{}~]", " ", _COMMAND_RE.sub(" ", words)) if written.strip() else None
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


_SUFFIXES = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"})
_BETWEEN = r"(?:\s+|(?<=\.)\s*)"  # two words of a name; "A.B. Lovelace" has no space
_BESIDE = ("作者", "与", "和", "及")


def _parts(name: str) -> tuple[list[str], list[str]]:
    """Given names and family name (with "van der" and the like) of a name in Latin letters, folded."""
    family, comma, given = name.partition(",")
    if comma:
        return _fold(given).split(), _fold(family).split()
    words = name.split()
    while len(words) > 2 and words[-1].casefold() in _SUFFIXES:
        words.pop()
    first = next((i for i, word in enumerate(words) if i and word[0].islower()), len(words) - 1)
    return _fold(" ".join(words[:first])).split(), _fold(" ".join(words[first:])).split()


def _word(word: str) -> str:
    return r"[\s-]*".join(re.escape(part) for part in word.split("-") if part)


def _given(word: str) -> str:
    """A given name or its initials: ``jean-pierre``, ``j.-p.``"""
    return f"(?:{_word(word)}|" + r"[\s-]*".join(re.escape(part[0]) + r"\." for part in word.split("-") if part) + ")"


def _apart(char: str) -> bool:
    return not char or char.isspace() or unicodedata.category(char)[0] in "PZS"


class Person:
    """An author as the texts are searched for them (``number``: the place in ``paper.toml``, from 1)."""

    def __init__(self, number: int, author: PaperAuthor) -> None:
        self.number = number
        name = unicodedata.normalize("NFKC", author.name)
        self.chinese = _fold("".join(CJK_RE.findall(name)))
        # without what stands in brackets: "Li Wei (李伟)", "Robert (Bob) Smith"
        latin = " ".join(re.sub(r"\([^)]*\)", " ", CJK_RE.sub(" ", name)).split())
        given, family = _parts(latin) if re.search(r"[^\W\d_]", latin) else ([], [])
        self.one_word = bool(family) and not given
        self.plain = {p for p in (_squash(_fold(name)), _squash(_fold(latin)), self.chinese) if len(p) > 1}
        # the same person as an author of a cited work: family name and first letter, in either order
        self.keys = {self.chinese} - {""}
        if given:
            self.keys |= {f"{' '.join(family)} {given[0][0]}", f"{' '.join(given)} {family[0][0]}"}
        patterns: list[tuple[str, str]] = []
        if len(self.chinese) > 1:
            patterns.append(("name", r"[\s·•]*".join(map(re.escape, self.chinese))))
        if family:
            last = r"\s+".join(map(_word, family))
            first = "".join(_given(w) if not i else f"(?:{_BETWEEN}{_given(w)})?" for i, w in enumerate(given))
            whole = f"(?:{first}{_BETWEEN}{last}|{last},?\\s+{first})" if given else last
            patterns.append(("name", rf"(?<![a-z0-9]){whole}(?![a-z])"))
        if author.email:
            patterns.append(("email", r"(?<![\w.+-])" + re.escape(_fold(author.email)) + r"(?![\w-])"))
        if author.orcid:
            patterns.append(("orcid", r"[\s-]*".join(_fold(author.orcid).split("-"))))
        self._patterns = [(kind, re.compile(pattern)) for kind, pattern in patterns]

    def hits(self, text: str) -> list[Hit]:
        """Where ``text`` (folded) names the author; a name that is part of the e-mail address does not count twice."""
        found = [Hit(k, self.number, m.start(), m.end(), k != "name" or self._sure(text, m)) for k, p in self._patterns for m in p.finditer(text)]
        mails = [h for h in found if h.kind == "email"]
        return [h for h in found if h.kind != "name" or not any(h.start < m.end and m.start < h.end for m in mails)]

    def _sure(self, text: str, match: re.Match[str]) -> bool:
        """Two Chinese characters are often an ordinary word (高峰): they are the name only where they stand alone. One
        Latin word never is for sure."""
        if not CJK_RE.match(match[0]):
            return not self.one_word
        before, after = text[max(0, match.start() - 2) : match.start()], text[match.end() : match.end() + 2]
        return len(self.chinese) > 2 or (
            (_apart(before[-1:]) or before.endswith(_BESIDE)) and (_apart(after[:1]) or after.startswith(_BESIDE))
        )

    def wrote(self, work: Mapping[str, Any]) -> bool:
        """Whether a cited work (CSL) names them among its authors."""
        for author in work.get("author") or []:
            last_name = f"{author.get('non-dropping-particle') or ''} {author.get('family') or ''}"
            family, given = (" ".join(_fold(part).split()) for part in (last_name, str(author.get("given") or "")))
            if not family and (literal := str(author.get("literal") or "").strip()):
                first, last = _parts(literal)
                family, given = " ".join(last), " ".join(first)
            if f"{family} {given[:1]}" in self.keys or (family + given).replace(" ", "") in self.keys:
                return True
        return False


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

    def add(self, code: str, words: str, file: str | None = None, **at: Any) -> None:
        """``words``: the sentence, which goes into the hash only."""
        digest = hashlib.sha256("\0".join((code, file or "pdf", "".join(words.split()))).encode()).hexdigest()
        self.found.setdefault(digest, NamePlace(code=code, file=file, hash=digest, **at))

    def hits(self, text: str) -> list[Hit]:
        return [hit for person in self.people for hit in person.hits(text)]

    def link(self, url: str, file: str | None = None, *, known: Sequence[Hit] = (), **at: Any) -> None:
        """``known``: what the line of the link shows already."""
        url = url.replace("\\", "").strip("{} ")
        text = _fold(url)
        hits = [hit for hit in self.hits(text) if hit.kind != "name"]
        for hit in hits:
            if (hit.kind, hit.author) not in {(k.kind, k.author) for k in known}:
                self.add(f"{hit.kind}_in_text", text, file, **at)
        person, site = _site(url)
        named = any(len(plain) > 5 and plain in _squash(text) for p in self.people for plain in p.plain)
        if not hits and (person or named):
            self.add("link_may_identify", text, file, host=site, **at)


def _sources(prepared: Prepared) -> Iterator[tuple[str, int | None, str]]:
    """``(file, line, text)`` of what is printed, without the acknowledgements: they are left out. ``line``: of a
    setting in ``paper.toml``; ``None`` for a section, whose text has its own."""
    toml, statement = prepared.toml, prepared.disclosure.text if prepared.disclosure.include else None
    for rel, text in prepared.sources.items():
        if rel != "sections/acknowledgements.tex":
            yield rel, None, text
    settings = ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        settings = (prepared.paper_dir / "paper.toml").read_text("utf-8")
    for key, texts in (("title", [toml.title]), ("short_title", [toml.format.short_title]), ("keywords", toml.keywords), ("statement", [statement])):
        at = re.search(rf"(?m)^[ \t]*{key}[ \t]*=", settings)
        for value in texts:
            if value:
                yield "paper.toml", settings.count("\n", 0, at.start()) + 1 if at else 1, value


def check(prepared: Prepared, pdf: bytes, pages_of_references: Sequence[int]) -> tuple[bool | None, list[NamePlace]]:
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
            line = text.number(hit.start)
            by_line.setdefault(line, []).append(hit)
            explained.setdefault((hit.kind, hit.author), []).append(text.beside(hit.start, hit.end))
            places.add(
                f"{hit.kind}_in_text" if hit.sure else "name_maybe", text.sentence(hit.start, hit.end), file,
                line=line, author=None if hit.sure else hit.author,
            )  # fmt: skip
        for region in regions(source) if setting is None else ():
            if region.kind == "url":
                url, line = source[region.start : region.end], source.count("\n", 0, region.start) + 1
                links.add(_bare(url))
                places.link(url, file, known=by_line.get(line, ()), line=line)

    cited = {p.number for p in people if any(p.wrote(entry.csl) for entry in prepared.library)}

    def is_explained(text: _Text, hit: Hit) -> bool:
        left, right = text.beside(hit.start, hit.end)
        return any(
            not (before or after) or _ends_alike(before, left) or _ends_alike(after[::-1], right[::-1])
            for before, after in explained.get((hit.kind, hit.author), ())
        )

    text = _Text(lines)
    for hit in places.hits(text.text):
        page = text.number(hit.start)
        if is_explained(text, hit) or (hit.author in cited and page in pages_of_references):
            continue
        code = ("name_on_page" if hit.kind == "name" else f"{hit.kind}_in_text") if hit.sure else "name_maybe"
        # not the whole sentence: the words of a figure or a page head have no end
        words = text.sentence(hit.start, hit.end, reach=60)
        places.add(code, words, page=page, author=None if hit.sure else hit.author)
    references = _bare(prepared.generated.get("library.bib", ""))
    for page, url in _links(pdf):
        if _bare(url) not in links and _bare(url) not in references:
            places.link(url, page=page)
    for file, value in _properties(prepared, pdf):
        text = _Text([(1, value)])
        if any(hit.sure and not is_explained(text, hit) for hit in places.hits(text.text)):
            places.add("name_in_metadata", text.text, file)
    order = {code: n for n, code in enumerate(BLOCKING)}
    return shown, sorted(places.found.values(), key=lambda place: order.get(place.code, len(order)))


def _ends_alike(a: str, b: str) -> bool:
    size = min(len(a), len(b))
    return size > 2 and a[-size:] == b[-size:]


def _on_the_title_page(prepared: Prepared, people: Sequence[Person], lines: Sequence[str]) -> bool | None:
    """Whether the PDF names an author before its first section. ``None``: its text cannot be read well enough to
    say no (not even the title is found)."""
    first = next((n for n in prepared.toml.sections if n not in ("abstract", "acknowledgements")), "")
    source = prepared.sources.get(f"sections/{first}.tex", "")
    heading = ""
    for offset, name in control_words(source):
        group = read_group(source, skip_space(source, offset + 1 + len(name))) if name in ("section", "chapter") else None
        if group is not None:
            heading = _squash(SourceText(group[0]).text)
            break
    page = [_squash(_fold(line)) for line in lines]
    # its own number before it, and the line number of a review version behind it
    end = next((n for n, line in enumerate(page) if heading and heading in line and len(line) <= len(heading) + 9), len(page))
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


def _properties(prepared: Prepared, pdf: bytes) -> Iterator[tuple[str | None, str]]:
    """``(figure, text)`` of what the PDF and the figures in it say about themselves. pdfTeX copies the properties of a
    PDF figure, and every engine keeps the head of a JPEG picture (camera, author, comment)."""
    from pypdf import PdfReader

    def of(data: bytes) -> Iterator[str]:
        reader = PdfReader(io.BytesIO(data))
        yield from (str(value) for value in (reader.metadata or {}).values())
        meta = reader.root_object.get("/Metadata")
        if meta is not None:
            yield re.sub(r"<[^>]*>", " ", meta.get_object().get_data().decode("utf-8", "replace"))

    for value in of(pdf):
        yield None, value
    for written, data in prepared.figure_data.items():
        file = f"{prepared.rel_dir}/{written}"
        if written.lower().endswith(".pdf") and prepared.template.spec.engine == "pdflatex":
            yield from ((file, value) for value in of(data))
        elif written.lower().endswith((".jpg", ".jpeg")):
            head = data[: max(0, data.find(b"\xff\xda"))]  # the picture itself begins there
            yield file, re.sub(r"[^\w.,@ -]+", " ", head.decode("utf-8", "ignore"))
