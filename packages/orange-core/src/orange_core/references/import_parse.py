"""Pure, stdlib-only parsers for exported reference lists (RIS, EndNote tagged / XML, NoteExpress,
RefWorks, BibTeX). No I/O, linear in input size; one damaged record never affects another."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from xml.parsers import expat

from orange_core.literature._text import HAN_CLASS
from orange_core.literature.bibtex import parse_bibtex, split_bibtex_authors
from orange_core.pdftext.chars import sanitize_text
from orange_core.references.errors import ImportTooLarge, ImportTooMany, ImportUnreadable

__all__ = [
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_ENTRIES",
    "MAX_PROBLEM_VALUE",
    "MAX_XML_DEPTH",
    "ImportFormat",
    "ParsedFile",
    "Problem",
    "RawField",
    "RawRecord",
    "decode_bytes",
    "detect_format",
    "parse_file",
]

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ENTRIES = 2000
MAX_XML_DEPTH = 32
MAX_PROBLEM_VALUE = 80


class ImportFormat(StrEnum):
    RIS = "ris"
    ENDNOTE_TAGGED = "endnote_tagged"
    ENDNOTE_XML = "endnote_xml"
    NOTEEXPRESS = "noteexpress"
    REFWORKS = "refworks"
    BIBTEX = "bibtex"


@dataclass(frozen=True)
class Problem:
    code: str
    line: int | None
    params: dict[str, str | int] = field(default_factory=dict)


@dataclass(frozen=True)
class RawField:
    name: str
    value: str
    line: int
    literal: bool = False


@dataclass
class RawRecord:
    line: int
    fields: list[RawField] = field(default_factory=list)
    key: str | None = None
    broken: str | None = None
    broken_line: int | None = None
    problems: list[Problem] = field(default_factory=list)
    attachments: int = 0
    notes: int = 0


@dataclass
class ParsedFile:
    format: ImportFormat
    encoding: str
    records: list[RawRecord]
    problems: list[Problem]
    sha256: str


# ============================================================================================
# A1 Decoding
# ============================================================================================


def _has_aligned_nul_pair(sample: bytes) -> bool:
    for i in range(0, len(sample) - 1, 2):
        if sample[i] == 0 and sample[i + 1] == 0:
            return True
    return False


def _decode_utf16(raw: bytes, codec: str, problems: list[Problem]) -> str:
    try:
        text = raw.decode(codec)
    except UnicodeDecodeError:
        text = raw.decode(codec, errors="replace")
        bad = text.count("\ufffd")
        if bad:
            problems.append(Problem(code="encoding_damaged", line=None, params={"count": bad}))
    if "\x00" in text:
        raise ImportUnreadable("file appears to be binary", details={"reason": "binary"})
    return text


def decode_bytes(data: bytes) -> tuple[str, str, list[Problem]]:
    """Decode raw bytes to LF-normalised text, reporting the detected encoding and any damage."""
    if len(data) > MAX_IMPORT_BYTES:
        limit_mb = MAX_IMPORT_BYTES // (1024 * 1024)
        raise ImportTooLarge(f"import file exceeds {limit_mb} MB", details={"limit_mb": limit_mb})
    if not data:
        raise ImportUnreadable("file is empty", details={"reason": "empty"})

    problems: list[Problem] = []
    text: str
    encoding: str

    if data.startswith(b"\xef\xbb\xbf"):
        body = data[3:]
        if b"\x00" in body:
            raise ImportUnreadable("file appears to be binary", details={"reason": "binary"})
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            text = body.decode("utf-8", errors="replace")
            bad = text.count("\ufffd")
            if bad:
                problems.append(Problem(code="encoding_damaged", line=None, params={"count": bad}))
        encoding = "utf-8"
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        codec = "utf-16-le" if data.startswith(b"\xff\xfe") else "utf-16-be"
        text = _decode_utf16(data[2:], codec, problems)
        encoding = "utf-16"
    else:
        sample = data[:400]
        if b"\x00" in sample:
            if _has_aligned_nul_pair(sample):
                raise ImportUnreadable("file appears to be binary", details={"reason": "binary"})
            even_nuls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
            odd_nuls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
            if odd_nuls >= 4 and odd_nuls >= 4 * even_nuls:
                text = _decode_utf16(data, "utf-16-le", problems)
                encoding = "utf-16"
            elif even_nuls >= 4 and even_nuls >= 4 * odd_nuls:
                text = _decode_utf16(data, "utf-16-be", problems)
                encoding = "utf-16"
            else:
                raise ImportUnreadable("file appears to be binary", details={"reason": "binary"})
        else:
            if b"\x00" in data:
                raise ImportUnreadable("file appears to be binary", details={"reason": "binary"})
            try:
                text = data.decode("utf-8")
                encoding = "utf-8"
            except UnicodeDecodeError:
                utf8_text = data.decode("utf-8", errors="replace")
                bad = utf8_text.count("\ufffd")
                good = len(utf8_text) - len(utf8_text.encode("ascii", errors="ignore")) - bad
                if good > 10 * bad:
                    text = utf8_text
                    encoding = "utf-8"
                    problems.append(Problem(code="encoding_damaged", line=None, params={"count": bad}))
                else:
                    text = data.decode("gb18030", errors="replace")
                    encoding = "gb18030"
                    gb_bad = text.count("\ufffd")
                    if gb_bad:
                        problems.append(Problem(code="encoding_damaged", line=None, params={"count": gb_bad}))

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ImportUnreadable("file is empty", details={"reason": "empty"})
    return text, encoding, problems


# ============================================================================================
# A2 Format detection
# ============================================================================================

_RIS_DETECT_RE = re.compile(r"^[ \t]*TY  ?- ", re.MULTILINE)
_ENW_0_DETECT_RE = re.compile(r"^%0 ", re.MULTILINE)
_ENW_T_DETECT_RE = re.compile(r"^%T ", re.MULTILINE)
_ENW_AD_DETECT_RE = re.compile(r"^%[AD] ", re.MULTILINE)
_ENW_TA_DETECT_RE = re.compile(r"^%[TA] ", re.MULTILINE)
_NE_DETECT_RE = re.compile(r"^\{Reference Type\}:", re.MULTILINE | re.IGNORECASE)
_RW_DETECT_RE = re.compile(r"^RT \S", re.MULTILINE)
_BIB_DETECT_RE = re.compile(r"^[ \t]*@[A-Za-z]+[ \t]*[{(]", re.MULTILINE)
_XML_RECORD_RE = re.compile(r"<record\b")
_XML_SIGNAL_RE = re.compile(r"<(?:ref-type|titles|contributors)\b")
_FORMATTED_LIST_RE = re.compile(
    r"^[ \t]*\[?\d+[\].][^\n]*\[(?:J|D|C|M|N|S|P|R|J/OL|EB/OL)\]", re.MULTILINE
)


def detect_format(text: str) -> ImportFormat:
    """Detect the reference export format purely from content (smallest marker offset wins)."""
    candidates: list[tuple[int, ImportFormat]] = []

    if m := _RIS_DETECT_RE.search(text):
        candidates.append((m.start(), ImportFormat.RIS))

    if m := _ENW_0_DETECT_RE.search(text):
        candidates.append((m.start(), ImportFormat.ENDNOTE_TAGGED))
    elif _ENW_T_DETECT_RE.search(text) and _ENW_AD_DETECT_RE.search(text):
        if m_ta := _ENW_TA_DETECT_RE.search(text):
            candidates.append((m_ta.start(), ImportFormat.ENDNOTE_TAGGED))

    if m := _NE_DETECT_RE.search(text):
        candidates.append((m.start(), ImportFormat.NOTEEXPRESS))

    if m := _RW_DETECT_RE.search(text):
        candidates.append((m.start(), ImportFormat.REFWORKS))

    if m := _BIB_DETECT_RE.search(text):
        candidates.append((m.start(), ImportFormat.BIBTEX))

    stripped = text.lstrip()
    if stripped.startswith("<") and _XML_RECORD_RE.search(text) and _XML_SIGNAL_RE.search(text):
        candidates.append((len(text) - len(stripped), ImportFormat.ENDNOTE_XML))

    if candidates:
        candidates.sort(key=lambda pair: pair[0])
        return candidates[0][1]

    if _FORMATTED_LIST_RE.search(text):
        raise ImportUnreadable(
            "formatted reference list is not supported", details={"reason": "formatted_list"}
        )
    raise ImportUnreadable("unrecognised reference file format", details={"reason": "unrecognised"})


# ============================================================================================
# A4 Field tables & single-value priority resolution
# ============================================================================================

_MULTI_VALUED: frozenset[str] = frozenset({"author", "editor", "keywords", "url", "serial"})

# Each format maps source tag -> (neutral_name, priority_rank). Smaller rank wins for single-valued fields.
# Special neutral names "_note", "_attachment", "_ignore" are counted/dropped.


def _build_map(
    spec: Sequence[tuple[str, Sequence[str]]],
    notes: Sequence[str],
    attachments: Sequence[str],
    ignored: Sequence[str] = (),
    *,
    casefold: bool = False,
) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    norm = (lambda s: s.casefold()) if casefold else (lambda s: s)
    for neutral, tags in spec:
        for rank, tag in enumerate(tags):
            out[norm(tag)] = (neutral, rank)
    for tag in notes:
        out[norm(tag)] = ("_note", 0)
    for tag in attachments:
        out[norm(tag)] = ("_attachment", 0)
    for tag in ignored:
        out[norm(tag)] = ("_ignore", 0)
    return out


_RIS_MAP = _build_map(
    [
        ("type", ("TY",)),
        ("title", ("TI", "T1")),
        ("author", ("AU", "A1")),
        ("editor", ("ED", "A2")),
        ("container", ("T2", "JO", "JF", "JA", "J2", "BT")),
        ("year", ("PY", "Y1", "DA")),
        ("volume", ("VL",)),
        ("issue", ("IS",)),
        ("start", ("SP",)),
        ("end", ("EP",)),
        ("publisher", ("PB",)),
        ("place", ("CY",)),
        ("number", ("M1",)),
        ("genre", ("M3",)),
        ("edition", ("ET",)),
        ("language", ("LA",)),
        ("doi", ("DO",)),
        ("url", ("UR",)),
        ("serial", ("SN",)),
        ("keywords", ("KW",)),
        ("abstract", ("AB", "N2")),
    ],
    notes=("N1",),
    attachments=("L1", "L2", "L3", "L4"),
    ignored=(
        "ER",
        "AD",
        "AN",
        "CA",
        "CN",
        "C1",
        "C2",
        "C3",
        "C4",
        "C5",
        "C6",
        "C7",
        "C8",
        "DB",
        "DP",
        "ID",
        "LB",
        "M2",
        "A3",
        "A4",
        "RN",
        "RP",
        "ST",
        "TA",
        "TT",
        "U1",
        "U2",
        "U3",
        "U4",
        "U5",
        "VO",
        "SE",
        "OP",
        "CT",
        "NV",
        "Y2",
        "T3",
        "AV",
        "J1",
        "LK",
        "RI",
        "CP",
        "PP",
        "A5",
        "A6",
    ),
)

_ENW_MAP = _build_map(
    [
        ("type", ("0",)),
        ("title", ("T",)),
        ("author", ("A",)),
        ("editor", ("E",)),
        ("container", ("J", "B")),
        ("year", ("D", "8")),
        ("volume", ("V",)),
        ("issue", ("N",)),
        ("pages", ("P",)),
        ("publisher", ("I",)),
        ("place", ("C",)),
        ("genre", ("9",)),
        ("edition", ("7",)),
        ("language", ("G",)),
        ("doi", ("R",)),
        ("url", ("U",)),
        ("serial", ("@",)),
        ("keywords", ("K",)),
        ("abstract", ("X",)),
        ("source_kind", ("~",)),
    ],
    notes=("Z",),
    attachments=(">",),
    ignored=(
        "+",
        "W",
        "F",
        "L",
        "M",
        "S",
        "Y",
        "1",
        "2",
        "3",
        "4",
        "6",
        "?",
        "!",
        "#",
        "$",
        "&",
        "(",
        ")",
        "*",
        "^",
        "=",
        "[",
        "]",
        "<",
        "H",
        "O",
        "Q",
    ),
)

_NE_MAP = _build_map(
    [
        ("type", ("Reference Type",)),
        ("title", ("Title",)),
        ("author", ("Author",)),
        ("editor", ("Editor",)),
        ("container", ("Journal", "Secondary Title", "Book Title", "Conference Name")),
        ("year", ("Year", "Date")),
        ("volume", ("Volume",)),
        ("issue", ("Issue",)),
        ("pages", ("Pages",)),
        ("publisher", ("Publisher",)),
        ("place", ("Place Published",)),
        ("number", ("Number",)),
        ("genre", ("Type of Work",)),
        ("edition", ("Edition",)),
        ("language", ("Language",)),
        ("doi", ("DOI",)),
        ("url", ("URL",)),
        ("serial", ("ISBN/ISSN",)),
        ("keywords", ("Keywords",)),
        ("abstract", ("Abstract",)),
    ],
    notes=("Notes",),
    attachments=("Attachment", "File"),
    casefold=True,
)

_RW_MAP = _build_map(
    [
        ("type", ("RT",)),
        ("title", ("T1",)),
        ("author", ("A1",)),
        ("editor", ("A2",)),
        ("container", ("JF", "T2", "JO")),
        ("year", ("YR", "FD")),
        ("volume", ("VO",)),
        ("issue", ("IS",)),
        ("start", ("SP",)),
        ("end", ("OP",)),
        ("publisher", ("PB",)),
        ("place", ("PP",)),
        ("edition", ("ED",)),
        ("language", ("LA",)),
        ("doi", ("DO",)),
        ("url", ("UL", "LK", "URL")),
        ("serial", ("SN",)),
        ("degree", ("CL",)),
        ("record_id", ("ID",)),
        ("pmid", ("PMID",)),
        ("keywords", ("K1",)),
        ("abstract", ("AB",)),
    ],
    notes=("NO",),
    attachments=(),
    ignored=(
        "SR",
        "A3",
        "A4",
        "A5",
        "A6",
        "T3",
        "AD",
        "AN",
        "SF",
        "CN",
        "DB",
        "DS",
        "IP",
        "RD",
        "ST",
        "SL",
        "LL",
        "CR",
        "WT",
        "WV",
        "WP",
        "OL",
        "PMCID",
        "AV",
        "OT",
        "U1",
        "U2",
        "U3",
        "U4",
        "U5",
        "U6",
        "U7",
        "U8",
        "U9",
        "U10",
        "U11",
        "U12",
        "U13",
        "U14",
        "U15",
    ),
)

_XML_MAP = _build_map(
    [
        ("title", ("titles/title",)),
        ("author", ("contributors/authors/author",)),
        ("editor", ("contributors/secondary-authors/author",)),
        ("container", ("titles/secondary-title", "periodical/full-title")),
        ("year", ("dates/year", "dates/pub-dates/date")),
        ("volume", ("volume",)),
        ("issue", ("number",)),
        ("pages", ("pages",)),
        ("publisher", ("publisher",)),
        ("place", ("pub-location",)),
        ("genre", ("work-type",)),
        ("edition", ("edition",)),
        ("language", ("language",)),
        ("doi", ("electronic-resource-num",)),
        ("url", ("urls/related-urls/url",)),
        ("serial", ("isbn",)),
        ("keywords", ("keywords/keyword",)),
        ("abstract", ("abstract",)),
    ],
    notes=("notes", "research-notes"),
    attachments=("urls/pdf-urls/url", "urls/text-urls/url", "urls/image-urls/url"),
)


_VISIBLE_ASCII_RE = re.compile(r"[\x21-\x7e]")
_MAX_RAW_MULTI: dict[str, int] = {
    "author": 501,
    "editor": 501,
    "keywords": 501,
    "url": 50,
    "serial": 50,
}


def _is_blank_line(line: str) -> bool:
    if not line or line.isspace():
        return True
    if _VISIBLE_ASCII_RE.search(line):
        return False
    return not sanitize_text(line).strip()


class _RecordBuilder:
    """Collects tagged values for one record and applies table-A4 priority rules on finish."""

    def __init__(
        self,
        line: int,
        tag_map: Mapping[str, tuple[str, int]],
        *,
        ris: bool = False,
        casefold: bool = False,
    ) -> None:
        self.line = line
        self.tag_map = tag_map
        self.ris = ris
        self.casefold = casefold
        self.problems: list[Problem] = []
        self._is_ris_thes = False
        self._notes = 0
        self._attachments = 0
        self._seq = 0
        # (neutral, rank) -> (seq, line, parts)
        self._single_by_rank: dict[tuple[str, int], tuple[int, int, list[str]]] = {}
        # (neutral, rank, seq, line, parts)
        self._multi: list[tuple[str, int, int, int, list[str]]] = []
        self._multi_counts: dict[tuple[str, int], int] = {}
        self._extra_et_al_kept = False
        self._active_parts: list[str] | None = None
        self._active_kind: str | None = None  # "field" | "note_empty" | "att_empty" | None

    @property
    def wants_continuation(self) -> bool:
        return self._active_kind is not None

    def add_tag(self, tag: str, value: str, line: int) -> None:
        self._active_parts = None
        self._active_kind = None
        piece = value.strip()
        if self.ris and tag == "TY" and piece.upper() == "THES":
            self._is_ris_thes = True
        if self.ris and self._is_ris_thes and tag == "A2":
            return
        lookup = tag.casefold() if self.casefold else tag
        mapped = self.tag_map.get(lookup)
        if mapped is None:
            return
        neutral, rank = mapped
        if neutral == "_ignore":
            return
        if neutral == "_note":
            if piece:
                self._notes += 1
            else:
                self._active_kind = "note_empty"
            return
        if neutral == "_attachment":
            if piece:
                self._attachments += 1
            else:
                self._active_kind = "att_empty"
            return

        seq = self._seq
        self._seq += 1

        if neutral in _MULTI_VALUED:
            bucket_key = (neutral, rank) if neutral == "url" else (neutral, 0)
            cap = _MAX_RAW_MULTI[neutral]
            # Reuse an immediately preceding empty slot for the same field so empty tags cannot fill the cap.
            if (
                self._multi
                and self._multi[-1][0] == neutral
                and self._multi[-1][1] == rank
                and not self._multi[-1][4]
            ):
                parts = [piece] if piece else []
                self._multi[-1] = (neutral, rank, seq, line, parts)
                self._active_parts = parts
                self._active_kind = "field"
                return
            count = self._multi_counts.get(bucket_key, 0)
            if count >= cap:
                if neutral == "author" and not self._extra_et_al_kept and piece:
                    low = piece.casefold()
                    if "et" in low or "others" in low or "等" in piece:
                        self._extra_et_al_kept = True
                        parts = [piece]
                        self._multi.append((neutral, rank, seq, line, parts))
                        self._active_parts = parts
                        self._active_kind = "field"
                return
            self._multi_counts[bucket_key] = count + 1
            parts = [piece] if piece else []
            self._multi.append((neutral, rank, seq, line, parts))
            self._active_parts = parts
            self._active_kind = "field"
            return

        key = (neutral, rank)
        existing = self._single_by_rank.get(key)
        if existing is not None and existing[2]:
            # CNKI writes two %P lines: the number of pages, then the page range.
            is_range = (
                self.tag_map is _ENW_MAP
                and neutral == "pages"
                and _PAGE_RANGE_RE.search(piece)
                and not _PAGE_RANGE_RE.search(existing[2][0])  # one line: stays linear
            )
            if not is_range:
                return
        parts = [piece] if piece else []
        self._single_by_rank[key] = (seq, line, parts)
        self._active_parts = parts
        self._active_kind = "field"

    def append_continuation(self, line_text: str) -> None:
        kind = self._active_kind
        if kind is None:
            return
        piece = line_text.strip()
        if not piece:
            return
        if kind == "field":
            assert self._active_parts is not None
            self._active_parts.append(piece)
        elif kind == "note_empty":
            self._notes += 1
            self._active_kind = None
        elif kind == "att_empty":
            self._attachments += 1
            self._active_kind = None

    def finish(self) -> RawRecord:
        single: dict[str, tuple[int, int, RawField]] = {}  # neutral -> (rank, seq, RawField)
        for (neutral, rank), (seq, line, parts) in self._single_by_rank.items():
            if not parts:
                continue
            val = parts[0] if len(parts) == 1 else " ".join(parts)
            prev = single.get(neutral)
            if prev is None or rank < prev[0]:
                single[neutral] = (rank, seq, RawField(name=neutral, value=val, line=line))

        chosen: list[tuple[int, RawField]] = [(seq, rf) for (_rank, seq, rf) in single.values()]
        url_fields: list[tuple[int, int, RawField]] = []
        for neutral, rank, seq, line, parts in self._multi:
            if not parts:
                continue
            val = parts[0] if len(parts) == 1 else " ".join(parts)
            rf = RawField(name=neutral, value=val, line=line)
            if neutral == "url":
                url_fields.append((rank, seq, rf))
            else:
                chosen.append((seq, rf))

        url_fields.sort(key=lambda item: (item[0], item[1]))
        chosen.sort(key=lambda item: item[0])
        fields = [rf for (_seq, rf) in chosen] + [rf for (_rank, _seq, rf) in url_fields]
        return RawRecord(
            line=self.line,
            fields=fields,
            problems=list(self.problems),
            attachments=self._attachments,
            notes=self._notes,
        )


# ============================================================================================
# A3 Format parsers
# ============================================================================================

_RIS_TAG_RE = re.compile(r"^[ \t]*([A-Z][A-Z0-9])  ?- ?(.*)$")
# Exactly two spaces before the hyphen: a tag line even when the tag is unknown. The looser form that
# _RIS_TAG_RE accepts counts for known tags only, so prose such as "US - China" continues a value.
_RIS_STRICT_TAG_RE = re.compile(r"^[ \t]*[A-Z][A-Z0-9]  -(?: |$)")
_ENW_TAG_RE = re.compile(r"^%(\S)(?: (.*))?$")
# CNKI leaves the space out before Chinese text.
_ENW_HAN_TAG_RE = re.compile(f"^%([AKTJYI])(?=[{HAN_CLASS}])(.*)$")
_PAGE_RANGE_RE = re.compile(r"\d\s*[-~\u2010-\u2015\uff0d\uff5e\u301c]\s*\d")
_NE_TAG_RE = re.compile(r"^\{([^{}\n]{1,60})\}: ?(.*)$")
_RW_TAG_RE = re.compile(r"^([A-Z][A-Z0-9]|PMID|PMCID|U1[0-5]|URL) (.*)$")
# CNKI also writes a few tags in lower case. Abstract lines such as "in 2020" or "is important for 3
# reasons" must stay text, so only these tags count, and only with a short value that holds a digit.
_RW_LOWER_TAG_RE = re.compile(r"^(vo|yr|op|sp|sn|is) (?=[^\n]{0,39}$)([^\n\d]*\d[^\n]*)$")
_RW_LOWER_ISSUE_RE = re.compile(r"^\S{1,12}$")
# CNKI theses and conference papers: the first author directly after "A1".
_RW_A1_RE = re.compile(r"^A1(?=[^\s\d])(.*)$")


def _record_outside(
    lineno: int, outside_count: int, outside_first: int | None
) -> tuple[int, int | None]:
    return outside_count + 1, (lineno if outside_first is None else outside_first)


def _parse_ris(lines: list[str], file_problems: list[Problem]) -> list[RawRecord]:
    records: list[RawRecord] = []
    current: _RecordBuilder | None = None
    outside_count = 0
    outside_first: int | None = None

    for lineno, line in enumerate(lines, 1):
        m = _RIS_TAG_RE.match(line)
        if m and (m.group(1) in _RIS_MAP or _RIS_STRICT_TAG_RE.match(line)):
            tag, val = m.group(1), m.group(2)
            if tag == "TY":
                if current is not None:
                    current.problems.append(Problem("unterminated_record", current.line, {}))
                    records.append(current.finish())
                current = _RecordBuilder(lineno, _RIS_MAP, ris=True)
                current.add_tag(tag, val, lineno)
            elif tag == "ER":
                if current is not None:
                    records.append(current.finish())
                    current = None
                else:
                    outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)
            elif current is not None:
                current.add_tag(tag, val, lineno)
            else:
                outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)
        elif current is not None:
            if current.wants_continuation and not _is_blank_line(line):
                current.append_continuation(line)
        elif not _is_blank_line(line):
            outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)

    if current is not None:
        current.problems.append(Problem("unterminated_record", current.line, {}))
        records.append(current.finish())

    if outside_count:
        file_problems.append(Problem("text_outside_record", outside_first, {"count": outside_count}))
    return records


def _parse_endnote_tagged(text: str, lines: list[str], file_problems: list[Problem]) -> list[RawRecord]:
    has_pct0 = bool(_ENW_0_DETECT_RE.search(text))
    records: list[RawRecord] = []
    current: _RecordBuilder | None = None
    outside_count = 0
    outside_first: int | None = None

    for lineno, line in enumerate(lines, 1):
        if not has_pct0 and _is_blank_line(line):
            if current is not None:
                records.append(current.finish())
                current = None
            continue
        m = _ENW_TAG_RE.match(line) or _ENW_HAN_TAG_RE.match(line)
        if m and m.group(1) in _ENW_MAP:
            tag, val = m.group(1), m.group(2) or ""
            if has_pct0 and tag == "0":
                if current is not None:
                    records.append(current.finish())
                current = _RecordBuilder(lineno, _ENW_MAP)
                current.add_tag(tag, val, lineno)
            elif current is not None:
                current.add_tag(tag, val, lineno)
            elif not has_pct0:
                current = _RecordBuilder(lineno, _ENW_MAP)
                current.add_tag(tag, val, lineno)
            else:
                outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)
        elif current is not None:
            if current.wants_continuation and not _is_blank_line(line):
                current.append_continuation(line)
        elif not _is_blank_line(line):
            outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)

    if current is not None:
        records.append(current.finish())

    if outside_count:
        file_problems.append(Problem("text_outside_record", outside_first, {"count": outside_count}))
    return records


def _parse_noteexpress(lines: list[str], file_problems: list[Problem]) -> list[RawRecord]:
    records: list[RawRecord] = []
    current: _RecordBuilder | None = None
    outside_count = 0
    outside_first: int | None = None

    for lineno, line in enumerate(lines, 1):
        m = _NE_TAG_RE.match(line)
        if m:
            label = m.group(1).strip()
            val = m.group(2)
            if label.casefold() == "reference type":
                if current is not None:
                    records.append(current.finish())
                current = _RecordBuilder(lineno, _NE_MAP, casefold=True)
                current.add_tag(label, val, lineno)
            elif current is not None:
                # Unknown labels reset active continuation target so their lines do not leak into earlier fields.
                current.add_tag(label, val, lineno)
            else:
                outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)
        elif current is not None:
            if current.wants_continuation and not _is_blank_line(line):
                current.append_continuation(line)
        elif not _is_blank_line(line):
            outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)

    if current is not None:
        records.append(current.finish())

    if outside_count:
        file_problems.append(Problem("text_outside_record", outside_first, {"count": outside_count}))
    return records


def _match_refworks_line(line: str, *, before_abstract: bool) -> tuple[str, str] | None:
    if m := _RW_TAG_RE.match(line):
        return (m.group(1), m.group(2)) if m.group(1) in _RW_MAP else None
    if m := _RW_LOWER_TAG_RE.match(line.rstrip()):
        tag, val = m.group(1), m.group(2)
        if tag != "is" or _RW_LOWER_ISSUE_RE.match(val):
            return tag.upper(), val
        return None
    if before_abstract and (m := _RW_A1_RE.match(line)):
        return "A1", m.group(1)
    return None


def _parse_refworks(lines: list[str], file_problems: list[Problem]) -> list[RawRecord]:
    records: list[RawRecord] = []
    current: _RecordBuilder | None = None
    outside_count = 0
    outside_first: int | None = None

    before_abstract = True
    for lineno, line in enumerate(lines, 1):
        matched = _match_refworks_line(line, before_abstract=before_abstract)
        if matched is not None:
            tag, val = matched
            if tag in ("RT", "AB"):
                before_abstract = tag == "RT"
            if tag == "RT":
                if current is not None:
                    records.append(current.finish())
                current = _RecordBuilder(lineno, _RW_MAP)
                current.add_tag(tag, val, lineno)
            elif current is not None:
                current.add_tag(tag, val, lineno)
            else:
                outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)
        elif current is not None:
            if current.wants_continuation and not _is_blank_line(line):
                current.append_continuation(line)
        elif not _is_blank_line(line):
            outside_count, outside_first = _record_outside(lineno, outside_count, outside_first)

    if current is not None:
        records.append(current.finish())

    if outside_count:
        file_problems.append(Problem("text_outside_record", outside_first, {"count": outside_count}))
    return records


# --- EndNote XML ----------------------------------------------------------------------------

_UNSAFE_XML_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)(?=[\s\[%<>]|$)", re.IGNORECASE)
_NL_RE = re.compile(r"\n")


class _XmlTooDeep(Exception):
    pass


class _EndNoteXmlTarget:
    """Streaming expat handlers that collect EndNote XML paths without building an element tree."""

    def __init__(self, start_line: int) -> None:
        self.builder = _RecordBuilder(start_line, _XML_MAP)
        self.depth = 0
        self._path: list[str] = []
        self._buf_stack: list[list[str]] = []
        self._line_stack: list[int] = []
        self._is_style: list[bool] = []
        self._ref_type_line: int | None = None
        self._ref_type_name: str | None = None

    def start(self, tag: str, attrib: dict[str, str], line: int) -> None:
        """``line``: the line of the file on which the start tag begins."""
        local = tag.rsplit("}", 1)[-1]
        self.depth += 1
        if self.depth > MAX_XML_DEPTH:
            raise _XmlTooDeep
        if local == "style":
            self._is_style.append(True)
            return
        self._is_style.append(False)
        if self.depth > 1:
            self._path.append(local)
        self._buf_stack.append([])
        self._line_stack.append(line)
        if self.depth == 2 and local == "ref-type":
            name = (attrib.get("name") or "").strip()
            if name:
                self._ref_type_name = name
                self._ref_type_line = line

    def data(self, text: str) -> None:
        if self._buf_stack:
            self._buf_stack[-1].append(text)

    def end(self, tag: str) -> None:
        self.depth -= 1
        if self._is_style.pop():
            return
        val = "".join(self._buf_stack.pop()).strip()
        elem_line = self._line_stack.pop()
        rel_path = "/".join(self._path)
        if self._path:
            self._path.pop()
        if rel_path and val and rel_path in _XML_MAP:
            self.builder.add_tag(rel_path, val, elem_line)

    def close(self) -> RawRecord:
        rec = self.builder.finish()
        if self._ref_type_name:
            rec.fields.insert(
                0, RawField(name="type", value=self._ref_type_name, line=self._ref_type_line or rec.line)
            )
        return rec


def _parse_xml_record(chunk: str, rec_line: int) -> RawRecord:
    target = _EndNoteXmlTarget(rec_line)
    parser = expat.ParserCreate(namespace_separator="}")

    def start(tag: str, attrib: dict[str, str]) -> None:
        target.start(tag, attrib, rec_line + parser.CurrentLineNumber - 1)

    parser.StartElementHandler = start
    parser.EndElementHandler = target.end
    parser.CharacterDataHandler = target.data
    parser.Parse(chunk, True)
    return target.close()


def _parse_endnote_xml(text: str) -> list[RawRecord]:
    starts = [m.start() for m in _XML_RECORD_RE.finditer(text)]
    if not starts:
        return []
    prefix = text[: starts[0]]
    if _UNSAFE_XML_RE.search(prefix):
        raise ImportUnreadable("unsafe XML construct", details={"reason": "unsafe_xml"})
    if len(starts) > MAX_IMPORT_ENTRIES:
        raise ImportTooMany(
            f"at most {MAX_IMPORT_ENTRIES} entries per import",
            details={"limit": MAX_IMPORT_ENTRIES, "count": len(starts)},
        )

    newlines = [m.start() for m in _NL_RE.finditer(text)]
    records: list[RawRecord] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(text)
        rec_line = bisect_left(newlines, start) + 1
        region = text[start:end]
        close_idx = region.rfind("</record>")
        if close_idx == -1:
            records.append(RawRecord(line=rec_line, broken="syntax", broken_line=rec_line))
            continue
        chunk = region[: close_idx + len("</record>")]
        if _UNSAFE_XML_RE.search(chunk):
            records.append(RawRecord(line=rec_line, broken="unsafe_xml", broken_line=rec_line))
            continue
        try:
            records.append(_parse_xml_record(chunk, rec_line))
        except _XmlTooDeep:
            records.append(RawRecord(line=rec_line, broken="too_deep", broken_line=rec_line))
        except expat.ExpatError as exc:
            err_line = rec_line + max(0, exc.lineno - 1)
            records.append(RawRecord(line=rec_line, broken="syntax", broken_line=err_line))
    return records


# --- BibTeX ---------------------------------------------------------------------------------

_BIB_SINGLE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("title", ("title",)),
    ("container", ("journal", "booktitle", "journaltitle")),
    ("year", ("year", "date")),
    ("volume", ("volume",)),
    ("issue", ("number", "issue")),
    ("pages", ("pages",)),
    ("publisher", ("publisher", "school", "institution", "organization")),
    ("place", ("address", "location")),
    ("genre", ("type",)),
    ("edition", ("edition",)),
    ("language", ("language", "langid")),
    ("doi", ("doi",)),
    ("url", ("url",)),
    ("pmid", ("pmid",)),
    ("abstract", ("abstract",)),
)
_BIB_NOTES = ("note", "annote")
_BIB_ATTACHMENTS = ("file", "pdf", "localfile")


def _parse_bibtex_records(text: str) -> list[RawRecord]:
    bib_records = parse_bibtex(text, max_entries=MAX_IMPORT_ENTRIES)
    if len(bib_records) > MAX_IMPORT_ENTRIES:
        raise ImportTooMany(
            f"at most {MAX_IMPORT_ENTRIES} entries per import",
            details={"limit": MAX_IMPORT_ENTRIES, "count": len(bib_records)},
        )
    records: list[RawRecord] = []
    for bib in bib_records:
        if bib.broken:
            records.append(
                RawRecord(
                    line=bib.line,
                    key=bib.key,
                    broken=bib.broken,
                    broken_line=bib.line,
                )
            )
            continue
        fields: list[RawField] = [RawField(name="type", value=bib.entry_type, line=bib.line)]
        for neutral, keys in _BIB_SINGLE:
            for k in keys:
                val = (bib.fields.get(k) or "").strip()
                if val:
                    fields.append(RawField(name=neutral, value=val, line=bib.field_lines.get(k, bib.line)))
                    break
        for role in ("author", "editor"):
            raw_people = bib.raw.get(role)
            if raw_people:
                pline = bib.field_lines.get(role, bib.line)
                for name, is_org in split_bibtex_authors(raw_people, max_authors=_MAX_RAW_MULTI[role]):
                    fields.append(RawField(name=role, value=name, line=pline, literal=is_org))
        for sk in ("issn", "isbn"):
            val = (bib.fields.get(sk) or "").strip()
            if val:
                fields.append(RawField(name="serial", value=val, line=bib.field_lines.get(sk, bib.line)))
        eprint = (bib.fields.get("eprint") or "").strip()
        prefix = (bib.fields.get("archiveprefix") or bib.fields.get("eprinttype") or "").strip().lower()
        if eprint and prefix == "arxiv":
            fields.append(RawField(name="eprint", value=eprint, line=bib.field_lines.get("eprint", bib.line)))
        kw = (bib.fields.get("keywords") or "").strip()
        if kw:
            fields.append(RawField(name="keywords", value=kw, line=bib.field_lines.get("keywords", bib.line)))
        notes = sum(1 for k in _BIB_NOTES if (bib.fields.get(k) or "").strip())
        attachments = sum(1 for k in _BIB_ATTACHMENTS if (bib.fields.get(k) or "").strip())
        records.append(
            RawRecord(
                line=bib.line,
                fields=fields,
                key=bib.key,
                attachments=attachments,
                notes=notes,
            )
        )
    return records


# ============================================================================================
# Entry point
# ============================================================================================


def parse_file(data: bytes) -> ParsedFile:
    """Decode, detect format, split and parse an exported reference list."""
    text, encoding, problems = decode_bytes(data)
    sha256 = hashlib.sha256(data).hexdigest()
    fmt = detect_format(text)
    lines = text.split("\n")

    if fmt is ImportFormat.RIS:
        records = _parse_ris(lines, problems)
    elif fmt is ImportFormat.ENDNOTE_TAGGED:
        records = _parse_endnote_tagged(text, lines, problems)
    elif fmt is ImportFormat.NOTEEXPRESS:
        records = _parse_noteexpress(lines, problems)
    elif fmt is ImportFormat.REFWORKS:
        records = _parse_refworks(lines, problems)
    elif fmt is ImportFormat.ENDNOTE_XML:
        records = _parse_endnote_xml(text)
    else:
        records = _parse_bibtex_records(text)

    if not records:
        raise ImportUnreadable("no entries found in file", details={"reason": "no_entries"})
    if len(records) > MAX_IMPORT_ENTRIES:
        raise ImportTooMany(
            f"at most {MAX_IMPORT_ENTRIES} entries per import",
            details={"limit": MAX_IMPORT_ENTRIES, "count": len(records)},
        )
    return ParsedFile(
        format=fmt,
        encoding=encoding,
        records=records,
        problems=problems,
        sha256=sha256,
    )
