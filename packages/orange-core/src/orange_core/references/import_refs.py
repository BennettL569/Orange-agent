"""Convert parsed :class:`RawRecord` items into CSL-JSON :class:`ImportRecord` values, check
duplicates against the library and within the file, and build the preview JSON."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from orange_core.literature import matching
from orange_core.literature._text import HAN_CLASS
from orange_core.literature.identifiers import (
    normalize_arxiv_id,
    normalize_doi,
    normalize_pmid,
    parse_identifier,
)
from orange_core.literature.library import csl_author, csl_year, item_aliases
from orange_core.literature.model import _CN_COMPOUND_SURNAMES, _ORG_WORDS, Author, WorkIds
from orange_core.pdftext.chars import hidden_character_kind, sanitize_text
from orange_core.references.import_parse import (
    MAX_PROBLEM_VALUE,
    ImportFormat,
    ParsedFile,
    Problem,
    RawField,
    RawRecord,
)

__all__ = [
    "DuplicateIndex",
    "DuplicateMatch",
    "ImportRecord",
    "convert_record",
    "convert_records",
    "preview_json",
]

_MAX_TITLE_URL = 2000
_MAX_ABSTRACT = 10_000
_MAX_KEYWORDS = 1000
_MAX_NAME = 200
_MAX_OTHER = 500
_MAX_AUTHORS = 500
_PREVIEW_AUTHORS = 10

_NON_SAFE_ASCII_RE = re.compile(r"[^\x20-\x7e\t\n]")
_HAN_RE = re.compile(f"[{HAN_CLASS}]")
_ALL_HAN_RE = re.compile(f"^[{HAN_CLASS}]+$")
_KANA_HANGUL_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_HAN_SPACE_RE = re.compile(f"(?<=[{HAN_CLASS}])[ \\t]+(?=[{HAN_CLASS}])")
_TRAILING_ET_AL_RE = re.compile(r"(?:,\s*|(?<![,\s])(?>\s+))(?:and\s+others|et\s+al\.?|others)$", re.IGNORECASE)
_STANDALONE_ET_AL = frozenset({"et al", "et al.", "others", "and others", "等"})
_SEMI_CHUNK_RE = re.compile(r"[^;；]+")
_COMMA_CHUNK_RE = re.compile(r"[^,，、]+")
_LAST_INITIAL_RE = re.compile(r"^(?:[A-Z]|[A-Z]\.(?:-?[A-Z]\.?)*)$")
_YEAR_RE = re.compile(r"(1\d{3}|20\d{2}|21\d{2})")
_DASH_RE = re.compile(r"[\u2013\u2014]|--+")
_LANG_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?$")
_SERIAL_PREFIX_RE = re.compile(r"^(?:ISSN|ISBN)\s*:?\s*", re.IGNORECASE)
_SERIAL_BODY_RE = re.compile(r"^[\d\s\-]+[\dXx]$")

_CONTAINER_TYPES = frozenset({"article-journal", "paper-conference", "chapter", "article-newspaper", "webpage"})
_NUMBER_TYPES = frozenset({"standard", "patent", "report"})

_TYPE_MAP: dict[str, str] = {}
for _csl_type, _aliases in (
    (
        "article-journal",
        (
            "jour",
            "ejour",
            "mgzn",
            "jfull",
            "abst",
            "inpr",
            "journal article",
            "electronic article",
            "magazine article",
            "期刊",
            "期刊论文",
            "article",
        ),
    ),
    (
        "paper-conference",
        (
            "conf",
            "cpaper",
            "conference proceedings",
            "conference paper",
            "conference proceeding",
            "会议论文",
            "inproceedings",
            "conference",
            "proceedings",
        ),
    ),
    (
        "thesis",
        (
            "thes",
            "thesis",
            "dissertation",
            "dissertation/thesis",
            "thesis/dissertation",
            "学位论文",
            "phdthesis",
            "mastersthesis",
        ),
    ),
    (
        "book",
        (
            "book",
            "ebook",
            "edbook",
            "book, whole",
            "book, edited",
            "edited book",
            "electronic book",
            "图书",
            "专著",
            "booklet",
            "manual",
        ),
    ),
    (
        "chapter",
        ("chap", "echap", "book section", "book, section", "incollection", "inbook"),
    ),
    ("report", ("rprt", "report", "报告", "techreport")),
    ("standard", ("stand", "standard", "标准")),
    ("patent", ("pat", "patent", "专利")),
    ("article-newspaper", ("news", "newspaper article", "报纸")),
    ("webpage", ("elec", "blog", "web page", "electronic source", "online", "electronic")),
    ("dataset", ("data", "dataset")),
    ("software", ("comp", "computer program", "software")),
    ("article", ("unpb", "unpublished work", "preprint", "unpublished")),
    ("document", ("gen", "generic", "miscellaneous", "misc")),
):
    for _alias in _aliases:
        _TYPE_MAP[_alias.casefold()] = _csl_type

_LANG_ZH = frozenset({"中文", "汉语", "chinese", "chi", "zho", "zh", "zh-cn"})
_LANG_EN = frozenset({"english", "英文", "eng", "en"})


@dataclass
class ImportRecord:
    index: int
    line: int
    csl: dict[str, Any]
    ids: WorkIds
    et_al: bool
    bib_key: str | None
    fingerprint: str
    problems: list[Problem] = field(default_factory=list)
    invalid: bool = False


@dataclass(frozen=True)
class DuplicateMatch:
    in_where: str  # "library" | "file"
    citekey: str | None
    index: int | None
    by: str
    title: str

    def as_json(self) -> dict[str, Any]:
        return {
            "in": self.in_where,
            "citekey": self.citekey,
            "index": self.index,
            "by": self.by,
            "title": self.title,
        }


# --- helpers --------------------------------------------------------------------------------


def _clip(value: str) -> str:
    return value[:MAX_PROBLEM_VALUE]


def _count_hidden(text: str) -> int:
    return sum(1 for ch in _NON_SAFE_ASCII_RE.findall(text) if hidden_character_kind(ch) is not None)


def _clean_value(text: str) -> str:
    return " ".join(sanitize_text(text).split())


def _strip_trailing_et_al(text: str) -> tuple[str, bool]:
    # Whitespace is already collapsed by _clean_value; ", and others" is 12 chars.
    tail_start = max(0, len(text) - 32)
    m = _TRAILING_ET_AL_RE.search(text, tail_start)
    if m is None:
        return text, False
    return text[: m.start()].strip(), True


def _tail_has_et_al(text: str) -> bool:
    tail = text[-40:].strip()
    if not tail:
        return False
    parts = re.split(r"[;；,，、]", tail)
    last = next((p.strip() for p in reversed(parts) if p.strip()), "")
    if not last:
        return False
    if len(last) <= 15 and last.casefold() in _STANDALONE_ET_AL:
        return True
    if _strip_trailing_et_al(last)[1]:
        return True
    return last.endswith("等") and len(last[:-1].strip()) >= 2


def _cap(
    value: str, limit: int, field_name: str, line: int, problems: list[Problem], shortened: set[str]
) -> str:
    if len(value) > limit:
        if field_name not in shortened:
            shortened.add(field_name)
            problems.append(Problem("field_shortened", line, {"field": field_name}))
        return value[:limit]
    return value


def _title_key(title: str) -> str:
    return matching.normalize_title(title) or title.casefold()


def _csl_author_display(person: dict[str, Any]) -> str:
    if person.get("literal"):
        return str(person["literal"])
    fam = person.get("family") if isinstance(person.get("family"), str) else None
    giv = person.get("given") if isinstance(person.get("given"), str) else None
    return Author(family=fam, given=giv).display_name


def _first_author_key(authors: Sequence[dict[str, Any]]) -> str:
    for person in authors:
        if isinstance(person, dict):
            disp = _csl_author_display(person)
            if disp:
                return matching.claimed_surname(disp) or ""
    return ""


def _fingerprint(ids: WorkIds, title_key: str, year: int | None, author_key: str) -> str:
    payload = json.dumps([ids.doi, ids.arxiv, ids.pmid, title_key, year, author_key], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _is_bracketed_organisation(name: str) -> bool:
    # "虚构石油(天津)工程技术有限公司": no person's name has brackets and this many characters.
    return "," not in name and any(c in "()（）" for c in name) and len(_HAN_RE.findall(name)) > 4


def _parse_single_person(name: str) -> Author:
    if "·" in name or (_ALL_HAN_RE.match(name) and len(name) > 4) or _is_bracketed_organisation(name):
        return Author(family=name)
    if "," not in name and not _HAN_RE.search(name) and not _ORG_WORDS.search(name):
        tokens = name.split()
        if len(tokens) >= 2 and _LAST_INITIAL_RE.match(tokens[-1]) and not _LAST_INITIAL_RE.match(tokens[0]):
            split_at = len(tokens) - 1
            while split_at > 1 and _LAST_INITIAL_RE.match(tokens[split_at - 1]):
                split_at -= 1
            return Author(family=" ".join(tokens[:split_at]), given=" ".join(tokens[split_at:]))
    return Author.parse(name)


def _parse_people(
    fields: Sequence[RawField],
    role: str,
    problems: list[Problem],
    shortened: set[str],
) -> tuple[list[dict[str, str]], bool]:
    authors: list[Author] = []
    et_al = False
    et_al_line: int | None = None
    overflowed = False

    def mark_overflow(line: int) -> None:
        nonlocal overflowed
        overflowed = True
        if role not in shortened:
            shortened.add(role)
            problems.append(Problem("field_shortened", line, {"field": role}))

    for rf in fields:
        if overflowed:
            if role == "author" and not et_al and _tail_has_et_al(rf.value):
                et_al = True
                et_al_line = rf.line
                break
            if role != "author" or et_al:
                break
            continue

        if rf.literal:
            if len(authors) >= _MAX_AUTHORS:
                mark_overflow(rf.line)
                continue
            val = _cap(rf.value, _MAX_NAME, role, rf.line, problems, shortened)
            if val:
                authors.append(Author(family=val))
            continue

        for m_chunk in _SEMI_CHUNK_RE.finditer(rf.value):
            chunk = m_chunk.group(0).strip()
            if not chunk:
                continue
            if len(chunk) <= 15 and chunk.casefold() in _STANDALONE_ET_AL:
                et_al = True
                et_al_line = et_al_line or rf.line
                continue
            chunk, had_et = _strip_trailing_et_al(chunk)
            if had_et:
                et_al = True
                et_al_line = et_al_line or rf.line
                if not chunk:
                    continue

            has_han = not chunk.isascii() and bool(_HAN_RE.search(chunk))
            if has_han and any(sep in chunk for sep in (",", "，", "、")):
                it = (m.group(0).strip() for m in _COMMA_CHUNK_RE.finditer(chunk))
                first_three: list[str] = []
                for p in it:
                    if p:
                        first_three.append(p)
                        if len(first_three) == 3:
                            break
                if len(first_three) == 2:
                    p0 = _HAN_SPACE_RE.sub("", first_three[0]).strip()
                    p1 = _HAN_SPACE_RE.sub("", first_three[1]).strip()
                    if (
                        p1 != "等"
                        and (len(p0) == 1 or p0 in _CN_COMPOUND_SURNAMES)
                        and 1 <= len(p1) <= 2
                    ):
                        if len(authors) >= _MAX_AUTHORS:
                            mark_overflow(rf.line)
                            break
                        fam = _cap(p0, _MAX_NAME, role, rf.line, problems, shortened)
                        giv = _cap(p1, _MAX_NAME, role, rf.line, problems, shortened)
                        if fam or giv:
                            authors.append(Author(family=fam, given=giv))
                        continue

                def _iter_candidates(head: list[str], tail: Iterable[str]) -> Iterable[str]:
                    yield from head
                    for x in tail:
                        if x:
                            yield x

                candidates: Iterable[str] = _iter_candidates(first_three, it)
            else:
                candidates = (chunk,)

            for item in candidates:
                name = _HAN_SPACE_RE.sub("", item).strip() if not item.isascii() else item.strip()
                if not name:
                    continue
                if len(name) <= 15 and name.casefold() in _STANDALONE_ET_AL:
                    et_al = True
                    et_al_line = et_al_line or rf.line
                    continue
                name, had_et2 = _strip_trailing_et_al(name)
                if had_et2:
                    et_al = True
                    et_al_line = et_al_line or rf.line
                    if not name:
                        continue
                if name.endswith("等") and len(name[:-1].strip()) >= 2:
                    et_al = True
                    et_al_line = et_al_line or rf.line
                    name = name[:-1].strip()
                if len(authors) >= _MAX_AUTHORS:
                    mark_overflow(rf.line)
                    break
                name = _cap(name, _MAX_NAME, role, rf.line, problems, shortened)
                person = _parse_single_person(name)
                if person.family or person.given:
                    authors.append(person)

            if overflowed:
                if role == "author" and not et_al and _tail_has_et_al(rf.value):
                    et_al = True
                    et_al_line = rf.line
                break

    if role == "author" and et_al:
        problems.append(Problem("authors_incomplete", et_al_line, {}))

    return [csl_author(a) for a in authors if a.family or a.given], et_al


def _normalize_pages(pages: str | None, start: str | None, end: str | None) -> str | None:
    def norm(s: str) -> str:
        return _DASH_RE.sub("-", s).strip()

    if pages:
        return norm(pages) or None
    if start and end:
        s, e = norm(start), norm(end)
        if not s:
            return e or None
        if "-" in s or not e or s == e:
            return s
        return f"{s}-{e}"
    if start:
        return norm(start) or None
    if end:
        return norm(end) or None
    return None


def _normalize_language(raw: str | None, title: str) -> str | None:
    if raw:
        val = raw.strip(" ;；\t")
        if val:
            low = val.casefold()
            if low in _LANG_ZH:
                return "zh"
            if low in _LANG_EN:
                return "en"
            if _LANG_TAG_RE.match(val):
                return val
    if title and _HAN_RE.search(title) and not _KANA_HANGUL_RE.search(title):
        return "zh"
    return None


def _extract_serials(values: Sequence[str]) -> tuple[str | None, str | None]:
    issn: str | None = None
    isbn: str | None = None
    for raw in values:
        for token in re.split(r"[;；]", raw):
            t = token.strip()
            if not t:
                continue
            body = _SERIAL_PREFIX_RE.sub("", t).strip()
            if not _SERIAL_BODY_RE.match(body):
                continue
            compact = re.sub(r"[^0-9Xx]", "", body).upper()
            if len(compact) == 8 and issn is None:
                issn = body
            elif len(compact) in (10, 13) and isbn is None:
                isbn = body
    return issn, isbn


def _valid_http_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname) and parts.username is None and parts.password is None


# --- record conversion ----------------------------------------------------------------------


def convert_record(raw: RawRecord, index: int, fmt: ImportFormat) -> ImportRecord:
    """Convert one :class:`RawRecord` into an :class:`ImportRecord`."""
    if raw.broken:
        problems = [Problem("broken_record", raw.broken_line or raw.line, {"reason": raw.broken}), *raw.problems]
        return ImportRecord(
            index=index,
            line=raw.line,
            csl={},
            ids=WorkIds(),
            et_al=False,
            bib_key=raw.key,
            fingerprint="",
            problems=problems,
            invalid=True,
        )

    problems: list[Problem] = list(raw.problems)
    shortened: set[str] = set()
    hidden_count = 0
    cleaned: list[RawField] = []
    for rf in raw.fields:
        raw_val = rf.value
        if _NON_SAFE_ASCII_RE.search(raw_val) is None:
            val = " ".join(raw_val.split())
        else:
            hidden_count += _count_hidden(raw_val)
            val = _clean_value(raw_val)
        if val:
            cleaned.append(RawField(name=rf.name, value=val, line=rf.line, literal=rf.literal))
    if hidden_count:
        problems.append(Problem("hidden_characters", raw.line, {"count": hidden_count}))

    single: dict[str, RawField] = {}
    multi: dict[str, list[RawField]] = {}
    for rf in cleaned:
        if rf.name in ("author", "editor", "keywords", "url", "serial"):
            multi.setdefault(rf.name, []).append(rf)
        elif rf.name not in single:
            single[rf.name] = rf

    def get_single(name: str, limit: int = _MAX_OTHER) -> tuple[str | None, int | None]:
        rf = single.get(name)
        if rf is None:
            return None, None
        return _cap(rf.value, limit, name, rf.line, problems, shortened), rf.line

    title, _title_line = get_single("title", _MAX_TITLE_URL)
    raw_type, type_line = get_single("type")
    container, _ = get_single("container")
    year_raw, year_line = get_single("year")
    volume, _ = get_single("volume")
    issue, _ = get_single("issue")
    start, _ = get_single("start")
    end, _ = get_single("end")
    pages_raw, _ = get_single("pages")
    publisher, _ = get_single("publisher")
    place, _ = get_single("place")
    number, _ = get_single("number")
    genre, _ = get_single("genre")
    edition, _ = get_single("edition")
    lang_raw, _ = get_single("language")
    doi_raw, doi_line = get_single("doi")
    pmid_raw, _ = get_single("pmid")
    eprint_raw, _ = get_single("eprint")
    abstract, _ = get_single("abstract", _MAX_ABSTRACT)
    degree, _ = get_single("degree")
    record_id, _ = get_single("record_id")
    source_kind, _ = get_single("source_kind")

    # Identifiers
    id_kwargs: dict[str, str] = {}
    if doi_raw:
        ndoi = normalize_doi(doi_raw)
        if ndoi is None:
            problems.append(Problem("bad_doi", doi_line, {"value": _clip(doi_raw)}))
        else:
            id_kwargs["doi"] = ndoi
    if eprint_raw:
        narx = normalize_arxiv_id(eprint_raw)
        if narx:
            id_kwargs["arxiv"] = narx
    if pmid_raw:
        npmid = normalize_pmid(pmid_raw)
        if npmid:
            id_kwargs["pmid"] = npmid

    # URLs: cap, extract missing identifiers, keep first valid http/https URL
    valid_url: str | None = None
    for uf in multi.get("url", ()):
        uval = _cap(uf.value, _MAX_TITLE_URL, "url", uf.line, problems, shortened)
        parsed_id = parse_identifier(uval)
        if parsed_id is not None:
            scheme, ident = parsed_id
            if scheme.value not in id_kwargs:
                id_kwargs[scheme.value] = ident
        if _valid_http_url(uval):
            if valid_url is None:
                valid_url = uval
        else:
            problems.append(Problem("url_ignored", uf.line, {}))

    ids = WorkIds(**id_kwargs)

    # Type
    csl_type = "document"
    # CNKI's EndNote export calls a standard a "Legal Rule or Regulation" and names the kind in %~.
    if source_kind and ("标准" in source_kind or "標準" in source_kind):
        csl_type = "standard"
        number, volume = number or volume, None
    elif raw_type:
        low_type = raw_type.casefold()
        mapped = _TYPE_MAP.get(low_type)
        if mapped is not None:
            csl_type = mapped
        else:
            problems.append(Problem("unknown_type", type_line, {"value": _clip(raw_type)}))
        if low_type == "phdthesis" and not genre:
            genre = "PhD thesis"
        elif low_type == "mastersthesis" and not genre:
            genre = "Master's thesis"
        if fmt is ImportFormat.BIBTEX and low_type in ("misc", "article") and ids.arxiv and eprint_raw:
            csl_type = "article"

    # Authors & editors
    csl_authors, et_al = _parse_people(multi.get("author", ()), "author", problems, shortened)
    csl_editors, _ = _parse_people(multi.get("editor", ()), "editor", problems, shortened)

    # Year
    year: int | None = None
    if year_raw:
        my = _YEAR_RE.search(year_raw)
        if my:
            year = int(my.group(1))
        else:
            problems.append(Problem("bad_year", year_line, {"value": _clip(year_raw)}))

    # Pages
    page = _normalize_pages(pages_raw, start, end)

    # Language
    language = _normalize_language(lang_raw, title or "")

    # Serials
    serial_vals = [
        _cap(sf.value, _MAX_OTHER, "serial", sf.line, problems, shortened) for sf in multi.get("serial", ())
    ]
    issn, isbn = _extract_serials(serial_vals)

    if csl_type == "thesis":
        genre = genre or degree
        issue = None  # CNKI puts the month of a thesis there.
    elif csl_type in ("standard", "patent"):
        number = number or record_id
        if csl_type == "patent" and fmt is ImportFormat.ENDNOTE_TAGGED:
            # A patent number in %@ is neither an ISSN nor an ISBN.
            other = (
                v for v in serial_vals if any(c.isdigit() for c in v) and _extract_serials([v]) == (None, None)
            )
            number = number or next(other, None)

    # Keywords
    kw_fields = multi.get("keywords", ())
    kw_joined = "; ".join(kf.value for kf in kw_fields if kf.value)
    if kw_joined:
        kw_joined = _cap(kw_joined, _MAX_KEYWORDS, "keywords", kw_fields[0].line, problems, shortened)

    # Assemble CSL item (without id and custom)
    csl: dict[str, Any] = {"type": csl_type}
    if title:
        csl["title"] = title
    if csl_authors:
        csl["author"] = csl_authors
    if csl_editors:
        csl["editor"] = csl_editors
    if year is not None:
        csl["issued"] = {"date-parts": [[year]]}
    if csl_type in _CONTAINER_TYPES and container:
        csl["container-title"] = container
    if csl_type == "thesis":
        school = publisher or container
        if school:
            csl["publisher"] = school
    elif publisher:
        csl["publisher"] = publisher
    if place:
        csl["publisher-place"] = place
    if volume:
        csl["volume"] = volume
    if csl_type in _NUMBER_TYPES:
        num = number or issue
        if num:
            csl["number"] = num
    elif issue:
        csl["issue"] = issue
    if page:
        csl["page"] = page
    if genre:
        csl["genre"] = genre
    if edition:
        csl["edition"] = edition
    if language:
        csl["language"] = language
    if issn:
        csl["ISSN"] = issn
    if isbn:
        csl["ISBN"] = isbn
    if ids.doi:
        csl["DOI"] = ids.doi
    if ids.pmid:
        csl["PMID"] = ids.pmid
    if ids.arxiv and csl_type == "article":
        csl["number"] = f"arXiv:{ids.arxiv}"
        csl["publisher"] = "arXiv"
    if valid_url:
        csl["URL"] = valid_url
    if abstract:
        csl["abstract"] = abstract
    if kw_joined:
        csl["keyword"] = kw_joined

    invalid = False
    if not title:
        problems.append(Problem("missing_title", raw.line, {}))
        invalid = True

    tkey = _title_key(title or "")
    akey = _first_author_key(csl_authors)
    fp = _fingerprint(ids, tkey, year, akey) if not invalid else ""

    return ImportRecord(
        index=index,
        line=raw.line,
        csl=csl,
        ids=ids,
        et_al=et_al,
        bib_key=raw.key,
        fingerprint=fp,
        problems=problems,
        invalid=invalid,
    )


def convert_records(parsed: ParsedFile) -> list[ImportRecord]:
    return [convert_record(raw, idx, parsed.format) for idx, raw in enumerate(parsed.records, 1)]


# --- duplicate detection --------------------------------------------------------------------


@dataclass(frozen=True)
class _IndexedEntry:
    in_where: str  # "library" | "file"
    citekey: str | None
    index: int | None
    title: str
    doi: str | None


class _Bucket:
    def __init__(self) -> None:
        self.by_alias: dict[str, _IndexedEntry] = {}
        self.by_fingerprint: dict[str, _IndexedEntry] = {}
        self.by_tya_any: dict[tuple[str, int | None, str], _IndexedEntry] = {}
        self.by_tya_nodoi: dict[tuple[str, int | None, str], _IndexedEntry] = {}

    def clone(self) -> _Bucket:
        copy = _Bucket()
        copy.by_alias = dict(self.by_alias)
        copy.by_fingerprint = dict(self.by_fingerprint)
        copy.by_tya_any = dict(self.by_tya_any)
        copy.by_tya_nodoi = dict(self.by_tya_nodoi)
        return copy

    def add_tya(self, key: tuple[str, int | None, str], entry: _IndexedEntry) -> None:
        self.by_tya_any.setdefault(key, entry)
        if not entry.doi:
            self.by_tya_nodoi.setdefault(key, entry)

    def find(self, rec: ImportRecord) -> DuplicateMatch | None:
        for alias in rec.ids.aliases():
            hit = self.by_alias.get(alias)
            if hit is not None:
                scheme = alias.partition(":")[0]
                return DuplicateMatch(hit.in_where, hit.citekey, hit.index, scheme, hit.title)
        if rec.fingerprint:
            hit = self.by_fingerprint.get(rec.fingerprint)
            if hit is not None:
                return DuplicateMatch(hit.in_where, hit.citekey, hit.index, "import", hit.title)
        title = str(rec.csl.get("title") or "")
        tkey = _title_key(title)
        if tkey:
            year = csl_year(rec.csl)
            akey = _first_author_key(rec.csl.get("author") or [])
            tya = (tkey, year, akey)
            # Same DOI is already caught by by_alias above; two different DOIs never match by title.
            candidate = self.by_tya_nodoi.get(tya) if rec.ids.doi else self.by_tya_any.get(tya)
            if candidate is not None:
                return DuplicateMatch(candidate.in_where, candidate.citekey, candidate.index, "title", candidate.title)
        return None


class DuplicateIndex:
    """Duplicate lookup over library items first, then earlier valid records of the file."""

    def __init__(self) -> None:
        self._library = _Bucket()
        self._file = _Bucket()
        self._lib_by_title: dict[str, str] = {}  # title_key -> first library citekey

    @classmethod
    def from_items(cls, items: Iterable[dict[str, Any]]) -> DuplicateIndex:
        index = cls()
        for item in items:
            index.add_library_item(item)
        return index

    def _clone(self) -> DuplicateIndex:
        copy = DuplicateIndex()
        copy._library = self._library.clone()
        copy._file = self._file.clone()
        copy._lib_by_title = dict(self._lib_by_title)
        return copy

    def add_library_item(self, item: dict[str, Any]) -> None:
        cid = str(item.get("id") or "")
        title = str(item.get("title") or "")
        custom = item.get("custom")
        meta = custom.get("orange") if isinstance(custom, dict) and isinstance(custom.get("orange"), dict) else {}
        raw_ids = meta.get("ids") if isinstance(meta.get("ids"), dict) else {}
        doi = normalize_doi(raw_ids.get("doi") or item.get("DOI"))
        entry = _IndexedEntry(in_where="library", citekey=cid, index=None, title=title, doi=doi)
        for alias in item_aliases(item):
            self._library.by_alias.setdefault(alias, entry)
        imp = meta.get("imported") if isinstance(meta.get("imported"), dict) else None
        fp = imp.get("fingerprint") if isinstance(imp, dict) else None
        if isinstance(fp, str) and fp:
            self._library.by_fingerprint.setdefault(fp, entry)
        tkey = _title_key(title)
        if tkey:
            self._lib_by_title.setdefault(tkey, cid)
            year = csl_year(item)
            akey = _first_author_key(item.get("author") or [])
            self._library.add_tya((tkey, year, akey), entry)

    def add_file_record(self, rec: ImportRecord, *, citekey: str | None = None) -> None:
        if rec.invalid:
            return
        title = str(rec.csl.get("title") or "")
        entry = _IndexedEntry(
            in_where="file",
            citekey=citekey,
            index=rec.index,
            title=title,
            doi=rec.ids.doi,
        )
        for alias in rec.ids.aliases():
            self._file.by_alias.setdefault(alias, entry)
        tkey = _title_key(title)
        if tkey:
            year = csl_year(rec.csl)
            akey = _first_author_key(rec.csl.get("author") or [])
            self._file.add_tya((tkey, year, akey), entry)

    def find_duplicate(self, rec: ImportRecord) -> DuplicateMatch | None:
        if rec.invalid:
            return None
        return self._library.find(rec) or self._file.find(rec)

    def same_title_citekey(self, rec: ImportRecord) -> str | None:
        if rec.invalid:
            return None
        tkey = _title_key(str(rec.csl.get("title") or ""))
        return self._lib_by_title.get(tkey) if tkey else None


# --- preview JSON ---------------------------------------------------------------------------


def _problem_json(p: Problem) -> dict[str, Any]:
    params: dict[str, str | int] = {}
    for k, v in p.params.items():
        params[k] = v[:MAX_PROBLEM_VALUE] if isinstance(v, str) else v
    return {"code": p.code, "line": p.line, "params": params}


def preview_json(parsed: ParsedFile, records: Sequence[ImportRecord], index: DuplicateIndex) -> dict[str, Any]:
    """Build the preview response shared by the service, REST API, CLI and web UI."""
    # Clone the index so file-internal tracking does not mutate the caller's index.
    working = index._clone()

    items: list[dict[str, Any]] = []
    counts = {"total": len(records), "new": 0, "duplicate": 0, "invalid": 0}

    for rec in records:
        rec_problems = list(rec.problems)
        dup: DuplicateMatch | None = None
        if rec.invalid:
            status = "invalid"
            counts["invalid"] += 1
        else:
            dup = working.find_duplicate(rec)
            if dup is not None:
                status = "duplicate"
                counts["duplicate"] += 1
            else:
                status = "new"
                counts["new"] += 1
                same_ck = working.same_title_citekey(rec)
                if same_ck is not None:
                    rec_problems.append(Problem("same_title", rec.line, {"citekey": same_ck}))
                working.add_file_record(rec)

        csl = rec.csl
        csl_authors = [a for a in (csl.get("author") or []) if isinstance(a, dict)]
        authors_display = [_csl_author_display(a) for a in csl_authors[:_PREVIEW_AUTHORS]]
        pub = csl.get("publisher")
        venue = csl.get("container-title") or (pub if isinstance(pub, str) and pub and pub != "arXiv" else None)

        items.append(
            {
                "index": rec.index,
                "line": rec.line,
                "status": status,
                "type": csl.get("type"),
                "title": csl.get("title") or "",
                "authors": authors_display,
                "author_count": len(csl_authors),
                "authors_incomplete": rec.et_al,
                "year": csl_year(csl),
                "venue": venue,
                "volume": csl.get("volume") or None,
                "issue": csl.get("issue") or None,
                "pages": csl.get("page") or None,
                "language": csl.get("language") or None,
                "doi": rec.ids.doi,
                "arxiv": rec.ids.arxiv,
                "pmid": rec.ids.pmid,
                "duplicate": dup.as_json() if dup is not None else None,
                "problems": [_problem_json(p) for p in rec_problems],
            }
        )

    return {
        "sha256": parsed.sha256,
        "format": parsed.format.value,
        "encoding": parsed.encoding,
        "counts": counts,
        "ignored": {
            "attachments": sum(r.attachments for r in parsed.records),
            "notes": sum(r.notes for r in parsed.records),
        },
        "problems": [_problem_json(p) for p in parsed.problems],
        "items": items,
    }
