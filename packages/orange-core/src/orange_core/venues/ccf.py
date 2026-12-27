"""The official CCF recommended list (plan D9: "官方 CCF 目录 PDF：仅提供下载器，不随包分发").

Orange never ships the CCF list. On an explicit user action (``orange venue download ccf``, the web
button, or ``orange init --download-ccf``) :func:`download_ccf` fetches:

1. the official PDF from www.ccf.org.cn — the link is read from the "By category" page
   (:data:`CCF_LANDING_URL`); if the page has no recognisable link the pinned URL
   (:data:`CCF7_PDF_URL`) is used. The PDF is checked against the pinned SHA-256: a different file is a
   warning (``ccf_pdf_changed``; CCF may publish errata), not an error. The edition stored with the
   records comes from the file itself (:func:`official_edition`: 第N版 of the link text, the year on the
   title page), so a newer edition is never stored under the 7th edition's label;
2. the open sources the plain downloader uses (:func:`orange_core.venues.importers.collect_ccf_open_records`):
   CCF journal lists from OpenAlex (CC0, with ISSNs) and conferences + CORE ranks from ccf-deadlines (MIT,
   with dblp keys);

and reconciles them (:func:`reconcile`): **the official PDF wins**. A non-official CCF record that
matches an official entry becomes one record with the official tier and the other source's ISSN /
abbreviation; a tier disagreement is listed in the report; non-official CCF records without an
official match are kept but marked ``extra.unconfirmed``. Matching is by dblp key (kind-aware: a
conference key never matches a journal; a key shared by differently-named entries is ambiguous and
skipped), then abbreviation, then name. An official list replaces everything stored for that CCF
edition — including matching entries of a CSV the user imported for the same edition, whose ISSN and
short name are kept; entries it does not contain stay, marked ``unconfirmed``. Open entries already on
this computer that were not fetched again are reconciled into it first, so their ISSNs and short names
survive; the previous official list's enrichment is carried over when its sources were not fetched
again (:func:`_carry_over`), so a repeated import without open data keeps its ISSNs.

www.ccf.org.cn answers automated requests with a refusal (HTTP 403, a challenge page, HTML instead of
the PDF): that is :class:`~orange_core.venues.errors.CcfSiteRefused`, and Orange never works around the
site's bot protection. If the official step fails but the open sources answer, they are written with
the warning ``ccf_official_unavailable`` — unless an official list of that edition is already stored,
which is then kept untouched (``ccf_official_kept``). A PDF the user saved from a browser is imported
by ``import_ccf_file`` with the same parser, reconciliation and stored result, without contacting
www.ccf.org.cn at all.

Only the hosts in :data:`CCF_HOSTS` are contacted (redirects to other hosts are refused,
:mod:`orange_core.venues.fetch`); the PDF is parsed and the records written in a worker thread, off the
server's event loop.

The PDF parser (:func:`parse_ccf_official_pdf`) reads text positions with pypdf: the table header row
gives the column centres; rows are anchored by their number; wrapped names, publishers ("IEEE/" +
"ACM"), abbreviations ("SIG-" + "METRICS") and URLs are joined; pages without a header continue the
previous table. Sanity checks (every kind and tier present, plausible counts) reject a PDF whose layout
changed instead of writing a wrong list.
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import io
import itertools
import json
import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel, Field

from orange_core.clock import utcnow
from orange_core.venues.errors import CcfFileRejected, CcfSiteRefused, VenueImportError
from orange_core.venues.importers import (
    CCF_EDITION,
    CCFDDL_ALLCONF_URL,
    OPENALEX_BASE,
    ImportResult,
    ImportWarning,
    RankRecord,
    _file_for,
    _warning,
    _write_records,
    collect_ccf_open_records,
    imports_dir,
    imports_lock,
    read_records,
)
from orange_core.venues.schema import VenueType

__all__ = [
    "CCF7_PDF_BYTES",
    "CCF7_PDF_SHA256",
    "CCF7_PDF_URL",
    "CCF_HOSTS",
    "CCF_LANDING_URL",
    "CCF_OFFICIAL_LICENSE",
    "CcfDownload",
    "CcfEntry",
    "CcfReport",
    "dblp_key",
    "download_ccf",
    "find_official_pdf",
    "find_official_pdf_link",
    "import_ccf_file",
    "official_edition",
    "parse_ccf_official_chunks",
    "parse_ccf_official_pdf",
    "reconcile",
    "report_path",
]

log = logging.getLogger(__name__)

CCF_LANDING_URL = "https://www.ccf.org.cn/Academic_Evaluation/By_category/"
# 第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）, verified 2026-12-04
CCF7_PDF_URL = (
    "https://www.ccf.org.cn/ccf/contentcore/resource/download"
    "?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F"
)
CCF7_PDF_SHA256 = "271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3"
CCF7_PDF_BYTES = 346777
CCF7_EDITION_NUMBER = 7
CCF7_YEAR = 2026
CCF_OFFICIAL_LICENSE = (
    "China Computer Federation (CCF); official list, downloaded by the user, not redistributed"
)
CCF_HOSTS = ("www.ccf.org.cn", "api.openalex.org", "ccfddl.com")
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 200  # the official 7th-edition file has 72
MAX_PAGE_BYTES = 2 * 1024 * 1024
_REFUSED_STATUSES = frozenset({401, 403, 405, 412, 429})
_LINK_TITLE_RE = re.compile(r"推荐国际学术会议和期刊目录")
# sanity floor per (kind, tier); the pinned 7th-edition PDF parses to journals A/B/C 37/113/145 and
# conferences 58/132/196 (681 entries; every one of the 60 sections is numbered 1..n without a gap)
_EXPECTED_MIN = {
    ("journal", "A"): 20,
    ("journal", "B"): 50,
    ("journal", "C"): 70,
    ("conference", "A"): 30,
    ("conference", "B"): 60,
    ("conference", "C"): 90,
}


# ----------------------------------------------------------------------------- landing page


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []  # (href, title + text)
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            a = dict(attrs)
            self._href = a.get("href")
            self._text = [a.get("title") or ""]

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, " ".join(t.strip() for t in self._text if t.strip())))
            self._href = None


def find_official_pdf(html: str, base_url: str = CCF_LANDING_URL) -> tuple[str, str] | None:
    """``(url, link text)`` of the official list on the CCF "By category" page: an ``<a>`` whose title
    or text names the recommended list and whose target is on www.ccf.org.cn (the host the download
    names). Prefers the 正式版 (final) edition and the newest 第N版. ``None`` when there is no such link."""
    parser = _Links()
    try:
        parser.feed(html)
    except Exception:
        return None
    candidates: list[tuple[int, int, str, str]] = []
    for href, text in parser.links:
        if not href or not _LINK_TITLE_RE.search(text):
            continue
        url = urljoin(base_url, href)
        host = (urlparse(url).hostname or "").lower()
        if urlparse(url).scheme != "https" or host != _CCF_SITE:
            continue
        edition = _edition_number(text)
        candidates.append((1 if "正式版" in text else 0, edition, url, text))
    if not candidates:
        return None
    best = max(candidates, key=lambda c: (c[0], c[1]))
    return best[2], best[3]


def find_official_pdf_link(html: str, base_url: str = CCF_LANDING_URL) -> str | None:
    """The URL part of :func:`find_official_pdf`."""
    found = find_official_pdf(html, base_url)
    return found[0] if found else None


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def official_edition(number: int | None, year: int | None, *, pinned_file: bool = False) -> str:
    """The edition label of a downloaded official list: ``7th-2026`` (:data:`CCF_EDITION`) for the
    pinned file or the 7th edition of 2026; ``<N>th-<year>`` / ``<N>th`` for another 第N版; ``<year>``
    when only the title-page year is known. Raises :class:`VenueImportError` when neither the link nor
    the file says which edition it is (the list is then not stored under a guessed label)."""
    if pinned_file:
        return CCF_EDITION
    if number and year:
        if number == CCF7_EDITION_NUMBER and year == CCF7_YEAR:
            return CCF_EDITION
        return f"{_ordinal(number)}-{year}"
    if number:
        return CCF_EDITION if number == CCF7_EDITION_NUMBER else _ordinal(number)
    if year:
        return CCF_EDITION if year == CCF7_YEAR else str(year)
    raise VenueImportError(
        "the edition of the CCF list cannot be determined (no 第N版 in the link, no year on the title page)",
        details={"reason": "unknown_edition"},
    )


_CCF_SITE = "www.ccf.org.cn"
_YEAR_RE = re.compile(r"(?:19|20)\d{2}(?=\s*年)")


def title_year(chunks: Sequence[Chunk]) -> int | None:
    """The year printed on the title page (``（2026年）``), or ``None``."""
    pages = sorted({c.page for c in chunks})
    if not pages:
        return None
    text = "".join(c.text for c in chunks if c.page == pages[0])
    m = _YEAR_RE.search(text)
    return int(m.group(0)) if m else None


_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _edition_number(text: str) -> int:
    m = re.search(r"第\s*([0-9]+|[一二三四五六七八九十]+)\s*版", text)
    if not m:
        return 0
    raw = m.group(1)
    if raw.isdigit():
        return int(raw)
    if raw == "十":
        return 10
    if raw.startswith("十"):
        return 10 + _CN_DIGITS.get(raw[1:], 0)
    return _CN_DIGITS.get(raw[0], 0) * (10 if raw.endswith("十") and len(raw) > 1 else 1)


# ----------------------------------------------------------------------------- PDF parsing


@dataclass(frozen=True)
class Chunk:
    """One text run of a PDF page: position (PDF user space, y up), rendered font size, text."""

    page: int
    x: float
    y: float
    size: float
    text: str


class CcfEntry(BaseModel):
    """One row of the official list."""

    kind: Literal["journal", "conference"]
    tier: Literal["A", "B", "C"]
    field: str = ""
    number: int
    abbr: str | None = None
    name: str
    publisher: str | None = None
    url: str | None = None
    dblp: str | None = None  # normalised dblp key, e.g. ``conf/iclr``
    former_name: str | None = None
    page: int


_COLUMNS = {"序号": "num", "简称": "abbr", "全称": "name", "出版社": "publisher", "网址": "url"}
_TIER_RE = re.compile(r"[一二三四]\s*、\s*([ABC])\s*类")
_DIGITS_RE = re.compile(r"^\d+$")
_FORMER_RE = re.compile(r"\s*[（(]\s*原\s*(.+?)\s*[)）]\s*$")
_DBLP_RE = re.compile(r"dblp\.(?:uni-trier\.de|org)/(?:db/)?((?:conf|journals)/[^/?#]+)", re.IGNORECASE)


def dblp_key(url: str | None) -> str | None:
    """``http://dblp.uni-trier.de/db/conf/iclr/index.html`` → ``conf/iclr`` (lower case)."""
    if not url:
        return None
    m = _DBLP_RE.search(url.replace(" ", ""))
    return m.group(1).lower() if m else None


def _char_em(ch: str) -> float:
    if ord(ch) > 0x2E80:
        return 1.0  # CJK
    if ch.isupper():
        return 0.68
    if ch.islower() or ch.isdigit():
        return 0.48
    return 0.3  # space and punctuation


def _width(text: str, size: float) -> float:
    """Rough rendered width (Times / SimSun proportions)."""
    return sum(_char_em(ch) for ch in text.strip()) * size


#: Glyph widths of Times Roman (1/1000 em), the font of the list's Latin text.
_TIMES = {
    ch: width
    for width, letters in {
        278: "ijlt", 333: "Ifr", 389: "Js", 444: "acez", 500: "bdghknopquvxy0123456789", 556: "FPS",
        611: "ELTZ", 667: "BCR", 722: "ADGHKNOQUVXYw", 778: "m", 889: "M", 944: "W",
    }.items()
    for ch in letters
}  # fmt: skip
_SPLIT_WORD_GAP = 0.08  # em; a real space is >= 0.13 em (typically 0.26) in the official file


def _splits_word(a: Chunk, b: Chunk) -> bool:
    """Two runs of one word (``I`` + ``CSOC``): the second starts exactly where the first one ends."""
    left, right = a.text.strip(), b.text.strip()
    if b.text[:1].isspace() or a.text[-1:].isspace() or not (left + right).isascii():
        return False
    if not (left.isalpha() and right[:1].isalpha()):
        return False
    end = a.x + sum(_TIMES[ch] for ch in left) * a.size / 1000
    return abs(b.x - end) <= _SPLIT_WORD_GAP * a.size


def _cjk(ch: str) -> bool:
    return ord(ch) > 0x2E80


def _join_words(parts: Sequence[str]) -> str:
    out = ""
    for part in (p.strip() for p in parts):
        if not part:
            continue
        if (
            not out
            or out.endswith(("-", "/", "(", "（"))
            or part.startswith(("-", "/", ")", "）", ",", ":", ";"))
            or (_cjk(out[-1]) and _cjk(part[0]))
        ):
            out += part
        else:
            out += " " + part
    return out


def _join_lines(column: str, parts: Sequence[str]) -> str:
    """Join the wrapped lines of one cell."""
    if column == "url":
        return "".join(p.strip() for p in parts)
    if column in ("abbr", "publisher"):
        out = ""
        for part in (p.strip() for p in parts):
            if not part:
                continue
            glue = not out or out.endswith(("-", "+", "/")) or part.startswith(("+", "/"))
            out = out + part if glue or (_cjk(out[-1]) and _cjk(part[0])) else f"{out} {part}"
        return out
    return _join_words(parts)


@dataclass
class _Table:
    kind: str | None = None
    tier: str | None = None
    area: str = ""
    centers: dict[str, float] = field(default_factory=dict)
    num_x: float = 110.0


def _lines(chunks: Sequence[Chunk]) -> list[list[Chunk]]:
    """Chunks grouped into visual lines (same baseline within 2.5 pt), top to bottom, left to right."""
    out: list[list[Chunk]] = []
    for c in sorted(chunks, key=lambda c: (-c.y, c.x)):
        if out and abs(out[-1][0].y - c.y) <= 2.5:
            out[-1].append(c)
        else:
            out.append([c])
    return [sorted(line, key=lambda c: c.x) for line in out]


def _segments(line_chunks: Sequence[Chunk]) -> list[list[Chunk]]:
    """Split one line into cell segments: a run starting with a space, or one far to the right of the
    previous run (a column gap), starts a new segment."""
    segs: list[list[Chunk]] = []
    for c in line_chunks:
        if segs:
            prev = segs[-1][-1]
            gap = c.x - (prev.x + _width(prev.text, prev.size))
            if not c.text.startswith((" ", "　")) and gap <= 1.4 * max(c.size, prev.size):
                segs[-1].append(c)
                continue
        segs.append([c])
    return segs


def _seg_text(seg: Sequence[Chunk]) -> str:
    words: list[str] = []
    for i, c in enumerate(seg):
        if i and _splits_word(seg[i - 1], c):
            words[-1] = words[-1].rstrip() + c.text.lstrip()
        else:
            words.append(c.text)
    return _join_words(words)


def _header_centers(line: Sequence[Chunk]) -> dict[str, float]:
    centers: dict[str, float] = {}
    for seg in _segments(line):
        label = "".join(c.text.strip() for c in seg)
        x0 = min(c.x for c in seg)
        x1 = max(c.x + _width(c.text, c.size) for c in seg)
        for key, column in _COLUMNS.items():
            if key in label:
                centers[column] = (x0 + x1) / 2
    return centers


def parse_ccf_official_chunks(chunks: Iterable[Chunk]) -> list[CcfEntry]:
    """Parse the positioned text of the official list (see the module docstring)."""
    by_page: dict[int, list[Chunk]] = {}
    for c in chunks:
        if c.size >= 5 and c.text.strip():  # tiny invisible runs (page artefacts) are ignored
            by_page.setdefault(c.page, []).append(c)
    table = _Table()
    entries: list[CcfEntry] = []
    for page in sorted(by_page):
        lines = _lines(by_page[page])
        events: list[tuple[float, str, Any]] = []  # (y, type, payload) in reading order
        pending_field: list[str] | None = None
        for line in lines:
            text = "".join(c.text for c in line).strip()
            compact = re.sub(r"\s+", "", text)
            big = max(c.size for c in line) >= 13
            y = line[0].y
            if big and "推荐国际学术" in compact and "目录" not in compact:
                if "期刊" in compact:
                    events.append((y, "kind", "journal"))
                elif "会议" in compact:
                    events.append((y, "kind", "conference"))
                continue
            if big and (m := _TIER_RE.search(compact)):
                events.append((y, "tier", m.group(1)))
                continue
            if big and (compact.startswith(("（", "(")) or pending_field is not None):
                pending_field = pending_field if pending_field is not None else []
                pending_field.append(compact)
                if compact.endswith(("）", ")")):
                    events.append((y, "field", "".join(pending_field).strip("（()）")))
                    pending_field = None
                continue
            if "序号" in compact:
                events.append((y, "header", _header_centers(line)))
                continue
            digits = [c for c in line if _DIGITS_RE.match(c.text.strip()) and c.x < table.num_x + 30]
            if digits and not big:
                number = int("".join(c.text.strip() for c in digits))
                events.append((y, "row", (number, {id(c) for c in digits})))
        cells = _assign_rows(lines, events)
        # walk the events in reading order, updating the table state
        row_index = 0
        for _y, kind, payload in sorted(events, key=lambda e: -e[0]):
            if kind == "kind":
                table.kind, table.area = payload, ""
            elif kind == "tier":
                table.tier = payload
            elif kind == "field":
                table.area = payload
            elif kind == "header":
                if {"abbr", "name"} <= set(payload):
                    table.centers = payload
                    table.num_x = payload.get("num", table.num_x)
            elif kind == "row":
                entry = _row(table, payload[0], cells.get(row_index, []), page)
                row_index += 1
                if entry is not None:
                    entries.append(entry)
    return entries


_BLOCK_GAP = 14.5  # lines of one row are ~12.5 pt apart; rows are >= ~17 pt apart


def _assign_rows(
    lines: Sequence[Sequence[Chunk]], events: Sequence[tuple[float, str, Any]]
) -> dict[int, list[Chunk]]:
    """``{row index: chunks}``: the lines between two non-row events (title, tier, header) are cut into
    blocks of closely spaced lines (a row's wrapped cells are centred on its number); a block with
    one row number belongs to that row, a block with several is split at the midpoints between them,
    a block without a number goes to the nearest row of its region. Every lookup is a binary search:
    a hostile page with thousands of lines must not hold the server."""
    rows = [(y, payload) for y, kind, payload in events if kind == "row"]
    row_index = {y: i for i, (y, _p) in enumerate(sorted(rows, key=lambda r: -r[0]))}
    anchor_ids = {cid for _y, (_n, ids) in rows for cid in ids}
    wall_set = {y for y, kind, _ in events if kind != "row"}
    walls = sorted(wall_set)

    def region_of(y: float) -> int:  # the number of walls below: one value per region
        return bisect.bisect_right(walls, y)

    def nearest(ys: Sequence[float], y: float, lo: int = 0, hi: int | None = None) -> float:
        """The closest of ``ys[lo:hi]`` (ascending); of two equally close ones the upper."""
        hi = len(ys) if hi is None else hi
        i = bisect.bisect_left(ys, y, lo, hi)
        return max(ys[max(lo, i - 1) : min(hi, i + 1)], key=lambda a: (-abs(a - y), a))

    cells: dict[int, list[Chunk]] = {}
    regions: dict[int, list[Sequence[Chunk]]] = {}
    for line in lines:
        if line[0].y not in wall_set:
            regions.setdefault(region_of(line[0].y), []).append(line)
    region_anchors: dict[int, list[float]] = {}
    for y in sorted(row_index):
        region_anchors.setdefault(region_of(y), []).append(y)
    for region, region_lines in regions.items():
        anchors = region_anchors.get(region)
        if not anchors:
            continue
        blocks: list[list[Sequence[Chunk]]] = []
        for line in region_lines:  # already top to bottom
            if blocks and blocks[-1][-1][0].y - line[0].y <= _BLOCK_GAP:
                blocks[-1].append(line)
            else:
                blocks.append([line])
        for block in blocks:
            top, bottom = block[0][0].y, block[-1][0].y
            lo, hi = bisect.bisect_left(anchors, bottom - 0.5), bisect.bisect_right(anchors, top + 0.5)
            for line in block:
                for c in line:
                    if id(c) in anchor_ids:
                        continue
                    if lo < hi:  # the block holds one or more row numbers
                        target = nearest(anchors, c.y, lo, hi)
                    else:
                        target = nearest(anchors, (top + bottom) / 2)
                    cells.setdefault(row_index[target], []).append(c)
    return cells


def _median_gap(ys: Sequence[float]) -> float | None:
    gaps = sorted(abs(a - b) for a, b in itertools.pairwise(ys) if abs(a - b) > 4)
    return gaps[len(gaps) // 2] if gaps else None


#: A name whose last word needs another one: the next line belongs to it (``Proceedings of the`` / ``IEEE``).
_UNFINISHED_RE = re.compile(r"(?:\b(?:the|of|for|on|in|and|at|to|with|by|from|a|an)|[&,/:-])$", re.IGNORECASE)


def _row(table: _Table, number: int, chunks: Sequence[Chunk], page: int) -> CcfEntry | None:
    if table.kind is None or table.tier is None or not table.centers:
        return None
    columns: dict[str, list[str]] = {}
    url_x0: float | None = None
    for line in _lines(chunks):
        for seg in _segments(line):
            text = _seg_text(seg)
            if not text:
                continue
            x_start = min(c.x for c in seg)
            if text.lower().startswith("http") or ("dblp" in text and "/" in text):
                column = "url"
                url_x0 = x_start if url_x0 is None else url_x0
            elif url_x0 is not None and x_start >= url_x0 - 4 and " " not in text:
                column = "url"  # the wrapped end of a URL
            else:
                x0 = min(c.x for c in seg)
                x1 = max(c.x + _width(c.text, c.size) for c in seg)
                mid = (x0 + x1) / 2
                column = min(table.centers.items(), key=lambda kv: abs(kv[1] - mid))[0]
                if column == "url" and columns.get("url"):
                    column = "url"  # a wrapped URL fragment
                elif column == "num":
                    column = "abbr"
            columns.setdefault(column, []).append(text)
    names = columns.get("name", [])
    publisher = _join_lines("publisher", columns.get("publisher", [])) or None
    if len(names) > 1 and names[-1] == publisher and not _UNFINISHED_RE.search(names[-2]):
        names = names[:-1]  # a stray copy of the publisher on a line of its own (Euro-Par, page 7)
    name = _join_lines("name", names)
    abbr = _join_lines("abbr", columns.get("abbr", [])) or None
    url = _join_lines("url", columns.get("url", [])) or None
    if not name and abbr:  # a row whose only text is in the short-name column
        name, abbr = abbr, None
    if not name:
        return None
    former = None
    if m := _FORMER_RE.search(name):
        former = m.group(1).strip() or None
        name = name[: m.start()].strip()
    if abbr and (m := _FORMER_RE.search(abbr)):
        abbr = abbr[: m.start()].strip() or None
    if publisher and (m := _FORMER_RE.search(publisher)):
        publisher = publisher[: m.start()].strip() or None
    return CcfEntry(
        kind=table.kind,  # type: ignore[arg-type]
        tier=table.tier,  # type: ignore[arg-type]
        field=table.area,
        number=number,
        abbr=abbr,
        name=name,
        publisher=publisher,
        url=url,
        dblp=dblp_key(url),
        former_name=former,
        page=page,
    )


def _chunks_from_pdf(data: bytes) -> list[Chunk]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if len(reader.pages) > MAX_PDF_PAGES:
        raise VenueImportError(
            f"the CCF list PDF has more than {MAX_PDF_PAGES} pages",
            details={"reason": "too_many_pages"},
        )
    out: list[Chunk] = []
    for number, page in enumerate(reader.pages, start=1):

        def visit(text: str, cm: Any, tm: Any, _font: Any, size: float, number: int = number) -> None:
            if not text or not text.strip():
                return
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            scale = math.hypot(tm[0], tm[1]) * math.hypot(cm[0], cm[1])
            out.append(Chunk(page=number, x=float(x), y=float(y), size=float(size * scale), text=text))

        page.extract_text(visitor_text=visit)
    return out


def check_entries(entries: Sequence[CcfEntry]) -> dict[str, int]:
    """Counts per ``<kind>-<tier>``; raises :class:`VenueImportError` when the parse is implausible."""
    counts: dict[str, int] = {}
    for e in entries:
        counts[f"{e.kind}-{e.tier}"] = counts.get(f"{e.kind}-{e.tier}", 0) + 1
    short = {f"{k}-{t}": n for (k, t), n in _EXPECTED_MIN.items() if counts.get(f"{k}-{t}", 0) < n}
    if short:
        raise VenueImportError(
            "the CCF list could not be read reliably (its layout may have changed)",
            details={"counts": counts, "too_few": short, "reason": "layout"},
        )
    return counts


def parse_ccf_official_pdf(data: bytes, *, check: bool = True) -> list[CcfEntry]:
    """Entries of the official CCF list PDF. ``check`` applies :func:`check_entries`."""
    return _parse_pdf(data, check=check)[0]


def _parse_pdf(data: bytes, *, check: bool = True) -> tuple[list[CcfEntry], int | None]:
    """``(entries, title-page year)`` of the official PDF (CPU work: run it in a thread)."""
    from pypdf.errors import FileNotDecryptedError

    try:
        chunks = _chunks_from_pdf(data)
    except VenueImportError:
        raise
    except Exception as exc:
        reason = "encrypted" if isinstance(exc, FileNotDecryptedError) else "unreadable"
        raise VenueImportError(
            f"the CCF list PDF cannot be read: {exc}", details={"reason": reason}
        ) from exc
    try:
        entries = parse_ccf_official_chunks(chunks)
        year = title_year(chunks)
    except Exception as exc:
        raise VenueImportError(
            "the CCF list could not be read reliably (its layout may have changed)",
            details={"reason": "layout"},
        ) from exc
    if check:
        check_entries(entries)
    return entries, year


def _read_user_pdf(data: bytes) -> tuple[list[CcfEntry], str, bool]:
    """``(entries, edition, pinned)`` of a PDF the user saved (CPU work: run it in a thread).
    Raises :class:`CcfFileRejected` when the file is not usable as the CCF list; the error never
    carries pypdf's text, the file name or any file content."""

    def rejected(reason: str) -> CcfFileRejected:
        return CcfFileRejected(
            f"the CCF PDF was rejected ({reason})",
            details={"reason": reason, "url": CCF_LANDING_URL, "expected_edition": CCF_EDITION},
        )

    if len(data) > MAX_PDF_BYTES:
        raise rejected("too_large")
    if not data.startswith(b"%PDF"):
        raise rejected("not_pdf")
    pinned = hashlib.sha256(data).hexdigest() == CCF7_PDF_SHA256
    try:
        entries, year = _parse_pdf(data)
        edition = official_edition(None, year, pinned_file=pinned)
    except VenueImportError as exc:
        reason = str(exc.details.get("reason") or "")
        if reason not in ("encrypted", "unreadable", "unknown_edition"):
            reason = "not_ccf_list"
        raise rejected(reason) from None
    return entries, edition, pinned


# ----------------------------------------------------------------------------- reconcile


class CcfConflict(BaseModel):
    name: str
    abbr: str | None = None
    official_tier: str
    other_tier: str
    other_source: str


class CcfReport(BaseModel):
    """What the official step found; stored as ``ccf-<edition>.report.json`` next to the data."""

    edition: str = CCF_EDITION
    official: bool = False  # the official PDF was used
    pdf_url: str | None = None
    pdf_sha256: str | None = None
    pdf_bytes: int | None = None
    checksum_matches_pinned: bool | None = None
    user_file: bool = False  # the PDF was given by the user, not downloaded
    link_from_page: bool = False  # the PDF link was read from the CCF page (else: the pinned URL)
    counts: dict[str, int] = Field(default_factory=dict)  # official entries per kind-tier
    matched: int = 0
    official_only: int = 0
    tier_conflicts: list[CcfConflict] = Field(default_factory=list)
    unconfirmed: list[str] = Field(default_factory=list)  # names of non-official records without a match
    official_error: str | None = None
    hosts: list[str] = Field(default_factory=list)
    retrieved_at: datetime | None = None


_NAME_RE = re.compile(r"[^0-9a-z]+")


def _norm(text: str | None) -> str:
    text = (text or "").casefold().replace("&", " and ")
    text = _NAME_RE.sub(" ", text).strip()
    if text.startswith("the "):
        text = text[4:]
    return text.replace(" ", "")


class _Index:
    """Official entries by one key. A key that differently named entries share (``conf/ccs`` for CCS and
    AsiaCCS, ``FSE`` for Fast Software Encryption and Foundations of Software Engineering) matches
    nothing: a wrong match would give a venue another one's tier. The same journal listed in two fields
    keeps its first entry."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], list[CcfEntry]] = {}

    def add(self, key: str, entry: CcfEntry) -> None:
        if not key:
            return
        known = self._entries.setdefault((entry.kind, key), [])
        if all(_norm(e.name) != _norm(entry.name) for e in known):
            known.append(entry)

    def get(self, key: str, kinds: Sequence[str]) -> CcfEntry | None:
        found = [e for kind in kinds for e in self._entries.get((kind, key), ())] if key else []
        return found[0] if len(found) == 1 else None


def reconcile(
    official: Sequence[CcfEntry],
    others: Sequence[RankRecord],
    *,
    pdf_url: str,
    retrieved_at: datetime,
    edition: str = CCF_EDITION,
    note: Mapping[str, Any] | None = None,
) -> tuple[list[RankRecord], CcfReport]:
    """Merge the official entries with the non-official records (see the module docstring).
    ``note`` is merged into ``extra`` of every official record (e.g. the user-file provenance)."""
    report = CcfReport(edition=edition, official=True, pdf_url=pdf_url, retrieved_at=retrieved_at)
    for e in official:
        report.counts[f"{e.kind}-{e.tier}"] = report.counts.get(f"{e.kind}-{e.tier}", 0) + 1
    by_dblp, by_name, by_former, by_abbr = _Index(), _Index(), _Index(), _Index()
    for e in official:
        by_dblp.add((e.dblp or "").split("/")[-1], e)
        by_name.add(_norm(e.name), e)
        by_former.add(_norm(e.former_name), e)
        by_abbr.add(_norm(e.abbr), e)
    enriched: dict[int, list[RankRecord]] = {}
    out: list[RankRecord] = []
    for rec in others:
        if rec.system != "ccf":
            out.append(rec)  # CORE ranks etc. are untouched
            continue
        dblp = str((rec.extra or {}).get("dblp") or "").strip().lower()
        if rec.venue_type is not None:
            kinds = ("conference",) if rec.venue_type == VenueType.CONFERENCE else ("journal",)
        elif dblp.startswith(("conf/", "journals/")):
            kinds = ("conference",) if dblp.startswith("conf/") else ("journal",)
        else:
            kinds = ("journal", "conference")  # a CSV without a type column says neither
        match = (
            by_dblp.get(dblp.split("/")[-1], kinds)
            or by_name.get(_norm(rec.name), kinds)
            or by_former.get(_norm(rec.name), kinds)
            or by_abbr.get(_norm(rec.abbr), kinds)
            # lists often have only the short name, in the name column
            or by_abbr.get(_norm(rec.name), kinds)
        )
        if match is None:
            extra = {**(rec.extra or {}), "unconfirmed": True}
            out.append(rec.model_copy(update={"extra": extra}))
            report.unconfirmed.append(rec.abbr or rec.name)
            continue
        if match.tier != rec.tier:
            report.tier_conflicts.append(
                CcfConflict(
                    name=match.name,
                    abbr=match.abbr,
                    official_tier=match.tier,
                    other_tier=rec.tier,
                    other_source=rec.source,
                )
            )
        enriched.setdefault(id(match), []).append(rec)
    for e in official:
        matches = enriched.get(id(e), [])
        issn = next((m.issn for m in matches if m.issn), None)
        eissn = next((m.eissn for m in matches if m.eissn), None)
        licenses = [CCF_OFFICIAL_LICENSE, *sorted({m.license for m in matches if m.license})]
        extra: dict[str, Any] = {"official": True, "field": e.field, "number": e.number, **(note or {})}
        if e.dblp:
            extra["dblp"] = e.dblp
        if e.publisher:
            extra["publisher"] = e.publisher
        if e.former_name:
            extra["former_name"] = e.former_name
        if matches:
            extra["enriched_from"] = sorted({m.source for m in matches})
            report.matched += 1
        else:
            report.official_only += 1
        out.append(
            RankRecord(
                name=e.name,
                issn=issn,
                eissn=eissn,
                abbr=e.abbr or next((m.abbr for m in matches if m.abbr), None),
                system="ccf",
                tier=e.tier,
                edition=edition,
                source=pdf_url,
                retrieved_at=retrieved_at,
                license="; ".join(dict.fromkeys(licenses)),
                venue_type=VenueType.CONFERENCE if e.kind == "conference" else VenueType.JOURNAL,
                extra=extra,
            )
        )
    return out, report


# ----------------------------------------------------------------------------- download


def report_path(home: Path | None = None, edition: str = CCF_EDITION) -> Path:
    from orange_core.venues.importers import edition_slug

    return imports_dir(home) / f"ccf-{edition_slug(edition)}.report.json"


class CcfDownload(BaseModel):
    results: list[ImportResult]
    report: CcfReport


def _host(url: str | None) -> str | None:
    if not url:
        return None
    return (urlparse(url).hostname or "").lower() or None


async def _get_bytes(client: httpx.AsyncClient, url: str, limit: int, hosts: Sequence[str]) -> bytes:
    from orange_core.venues.fetch import fetch

    response = await fetch(client, url, hosts=hosts, limit=limit)
    if response.status >= 400:
        raise VenueImportError(f"{url} returned HTTP {response.status}", details={"url": url})
    return response.content


async def _official(
    client: httpx.AsyncClient, landing_url: str | None, pdf_url: str | None, report: CcfReport
) -> tuple[list[CcfEntry], str]:
    """Entries of the official PDF and the edition they belong to (:func:`official_edition`)."""
    from orange_core.venues.fetch import fetch

    hosts = tuple(h for h in {_CCF_SITE, _host(landing_url), _host(pdf_url)} if h)
    url = pdf_url
    link_text = ""
    if url is None and landing_url:
        try:
            html = (await _get_bytes(client, landing_url, MAX_PAGE_BYTES, hosts)).decode("utf-8", "replace")
            found = find_official_pdf(html, landing_url)
            if found is not None:
                url, link_text = found
            report.link_from_page = url is not None
        except VenueImportError as exc:
            log.info("CCF landing page unavailable (%s); using the pinned PDF URL", exc.message)
    pinned_url = url is None
    url = url or CCF7_PDF_URL
    response = await fetch(client, url, hosts=hosts, limit=MAX_PDF_BYTES)
    data = response.content
    if response.status in _REFUSED_STATUSES or (
        response.status < 400 and data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<")
    ):
        raise CcfSiteRefused(
            f"www.ccf.org.cn refused the automatic download (HTTP {response.status})",
            details={"url": CCF_LANDING_URL, "status": response.status},
        )
    if response.status >= 400:
        raise VenueImportError(f"{url} returned HTTP {response.status}", details={"url": url})
    if not data.startswith(b"%PDF"):
        raise VenueImportError("the CCF download is not a PDF file", details={"url": url})
    report.pdf_url = url
    report.pdf_bytes = len(data)
    report.pdf_sha256 = hashlib.sha256(data).hexdigest()
    report.checksum_matches_pinned = report.pdf_sha256 == CCF7_PDF_SHA256
    entries, year = await asyncio.to_thread(_parse_pdf, data)
    number = _edition_number(link_text) or (CCF7_EDITION_NUMBER if pinned_url else 0)
    edition = official_edition(number or None, year, pinned_file=bool(report.checksum_matches_pinned))
    return entries, edition


def _carry_over(
    records: list[RankRecord], previous: Sequence[RankRecord], sources: set[str]
) -> list[RankRecord]:
    """Keep the enrichment of the previous official list when its sources were not fetched again:
    its ISSNs / short names, their attribution (``enriched_from``) and licence. The fresh official
    tier always wins; a previous entry missing from the new list is gone (an erratum may remove it),
    and no tier conflict is reported against a previous official record. If every old source was
    fetched again now, the fresh data is authoritative and nothing is carried over."""
    by_key: dict[tuple[Any, str, str], RankRecord] = {}
    for rec in previous:
        key = (rec.venue_type, str((rec.extra or {}).get("field") or ""), _norm(rec.name))
        by_key.setdefault(key, rec)
    out: list[RankRecord] = []
    for rec in records:
        extra = rec.extra or {}
        old = (
            by_key.get((rec.venue_type, str(extra.get("field") or ""), _norm(rec.name)))
            if extra.get("official")
            else None
        )
        old_sources = list((old.extra or {}).get("enriched_from") or []) if old is not None else []
        if old is None or not any(s not in sources for s in old_sources):
            out.append(rec)
            continue
        update: dict[str, Any] = {
            "extra": {**extra, "enriched_from": sorted(set(extra.get("enriched_from") or []) | set(old_sources))}
        }
        if rec.issn is None and rec.eissn is None:
            update["issn"], update["eissn"] = old.issn, old.eissn
        if rec.abbr is None:
            update["abbr"] = old.abbr
        parts = dict.fromkeys([*(rec.license or "").split("; "), *(old.license or "").split("; ")])
        update["license"] = "; ".join(p for p in parts if p)
        out.append(rec.model_copy(update=update))
    return out


def _store_official(
    entries: Sequence[CcfEntry],
    fetched: Sequence[RankRecord],
    *,
    source: str,
    edition: str,
    retrieved_at: datetime,
    note: Mapping[str, Any] | None,
    home: Path | None,
) -> tuple[list[ImportResult], CcfReport]:
    """Store an official list: it replaces everything stored for that CCF edition. Open entries
    already on this computer that were not fetched again are reconciled into it first, so their
    ISSNs and short names survive; unmatched ones stay, marked ``unconfirmed``. The previous
    official list's enrichment is carried over when its sources were not fetched again
    (:func:`_carry_over`)."""
    with imports_lock(home):
        sources = {r.source for r in fetched}
        existing = read_records(_file_for("ccf", edition, home))
        previous = [r for r in existing if (r.extra or {}).get("official")]
        stored = [r for r in existing if not (r.extra or {}).get("official") and r.source not in sources]
        records, merged = reconcile(
            entries,
            [*fetched, *stored],
            pdf_url=source,
            retrieved_at=retrieved_at,
            edition=edition,
            note=note,
        )
        records = _carry_over(records, previous, sources)
        official = [r for r in records if (r.extra or {}).get("official")]
        merged.matched = sum(1 for r in official if (r.extra or {}).get("enriched_from"))
        merged.official_only = len(official) - merged.matched
        return _write_records(records, home, replace_all={("ccf", edition)}), merged


async def _finish_official(
    entries: Sequence[CcfEntry],
    fetched: Sequence[RankRecord],
    *,
    source: str,
    edition: str,
    report: CcfReport,
    warnings: list[ImportWarning],
    home: Path | None,
    note: Mapping[str, Any] | None = None,
) -> CcfDownload:
    """Store the official list (:func:`_store_official`), finish the report and write it."""
    results, merged = await asyncio.to_thread(
        _store_official,
        entries,
        fetched,
        source=source,
        edition=edition,
        retrieved_at=report.retrieved_at or utcnow(),
        note=note,
        home=home,
    )
    report = report.model_copy(
        update={
            "official": True,
            "edition": edition,
            **{
                k: getattr(merged, k)
                for k in ("counts", "matched", "official_only", "tier_conflicts", "unconfirmed")
            },
        }
    )
    if report.tier_conflicts:
        warnings.append(_warning("ccf_tier_conflicts", count=len(report.tier_conflicts)))
    if report.unconfirmed:
        warnings.append(_warning("ccf_unconfirmed", count=len(report.unconfirmed)))
    for result in results:
        if (result.system, result.edition) == ("ccf", edition):
            result.warnings = [*warnings, *result.warnings]
    await asyncio.to_thread(_write_report, report, home)
    return CcfDownload(results=results, report=report)


async def download_ccf(
    client: httpx.AsyncClient,
    *,
    home: Path | None = None,
    official: bool = True,
    landing_url: str | None = CCF_LANDING_URL,
    pdf_url: str | None = None,
    openalex: bool = True,
    ccfddl: bool = True,
    api_key: str | None = None,
    mailto: str | None = None,
    delay_s: float = 1.0,
    openalex_base: str = OPENALEX_BASE,
    ccfddl_url: str = CCFDDL_ALLCONF_URL,
) -> CcfDownload:
    """Download the CCF list (official PDF + open sources), reconcile, write it to the imports folder
    and store the report. ``client`` is the caller's (User-Agent, proxy, timeouts). Raises
    :class:`VenueImportError` only when nothing at all could be obtained; a refused site with no open
    data either is :class:`~orange_core.venues.errors.CcfSiteRefused`. A stored official list is never
    overwritten by a failed download."""
    when = utcnow()
    report = CcfReport(retrieved_at=when)
    report.hosts = [h for h, on in zip(CCF_HOSTS, (official, openalex, ccfddl), strict=True) if on]
    warnings: list[ImportWarning] = []
    entries: list[CcfEntry] = []
    edition = CCF_EDITION
    refused: CcfSiteRefused | None = None
    unavailable: dict[str, Any] | None = None
    if official:
        try:
            entries, edition = await _official(client, landing_url, pdf_url, report)
        except VenueImportError as exc:
            refused = exc if isinstance(exc, CcfSiteRefused) else None
            report.official_error = exc.message
            unavailable = {
                "cause": "refused" if refused else "other",
                "reason": exc.message,
                "url": CCF_LANDING_URL,
            }
    others: list[RankRecord] = []
    open_error: VenueImportError | None = None
    if openalex or ccfddl:
        try:
            others = await collect_ccf_open_records(
                client,
                openalex=openalex,
                ccfddl=ccfddl,
                api_key=api_key,
                mailto=mailto,
                delay_s=delay_s,
                openalex_base=openalex_base,
                ccfddl_url=ccfddl_url,
                retrieved_at=when,
            )
        except VenueImportError as exc:
            open_error = exc
            if entries:
                warnings.append(_warning("ccf_enrichment_unavailable", reason=exc.message))
    if entries:
        if report.checksum_matches_pinned is False:
            warnings.append(_warning("ccf_pdf_changed", sha256=report.pdf_sha256 or ""))
        if edition != CCF_EDITION:
            warnings.append(_warning("ccf_new_edition", edition=edition))
        return await _finish_official(
            entries,
            others,
            source=report.pdf_url or CCF7_PDF_URL,
            edition=edition,
            report=report,
            warnings=warnings,
            home=home,
        )
    if not others:
        exc = open_error or VenueImportError(
            "no CCF records were downloaded", details={"error": str(open_error or "")}
        )
        if refused is not None:
            raise refused from exc
        raise exc
    results, kept_edition = await asyncio.to_thread(_store_open, others, home)
    if kept_edition is None:
        if unavailable is not None:
            warnings.append(_warning("ccf_official_unavailable", **unavailable))
    else:
        if unavailable is not None:
            warnings.append(_warning("ccf_official_kept", **{**unavailable, "edition": kept_edition}))
        stored_report = read_report(home, kept_edition)
        if stored_report is not None and stored_report.official:
            report = stored_report.model_copy(update={"official_error": report.official_error})
        else:
            counts: dict[str, int] = {}
            for rec in read_records(_file_for("ccf", kept_edition, home)):
                if (rec.extra or {}).get("official"):
                    kind = "conference" if rec.venue_type == VenueType.CONFERENCE else "journal"
                    key = f"{kind}-{rec.tier}"
                    counts[key] = counts.get(key, 0) + 1
            report = CcfReport(
                edition=kept_edition,
                official=True,
                retrieved_at=when,
                counts=counts,
                official_error=report.official_error,
            )
    target = ("ccf", kept_edition) if kept_edition else None
    first_ccf = next((r for r in results if r.system == "ccf"), None)
    # the warning goes to the kept result, else the first ccf result, else the first result at all
    # (with only CORE records there is no ccf result, and the refusal must still be shown)
    bearer = first_ccf or (results[0] if results else None)
    for result in results:
        mine = (result.system, result.edition) == target or (target is None and result is bearer)
        result.warnings = [*warnings, *result.warnings] if mine else list(result.warnings)
    if kept_edition is None:
        await asyncio.to_thread(_write_report, report, home)
    return CcfDownload(results=results, report=report)


def _store_open(
    records: Sequence[RankRecord], home: Path | None
) -> tuple[list[ImportResult], str | None]:
    """Write the open records under one lock. A CCF edition whose stored file holds an official
    record is not written: its kept file is reported first (count 0) and its edition returned, also
    when the open sources gave no CCF record at all (only CORE ranks)."""
    with imports_lock(home):
        kept: dict[str, list[RankRecord]] = {}
        for edition in sorted({CCF_EDITION, *(r.edition for r in records if r.system == "ccf")}):
            stored = read_records(_file_for("ccf", edition, home))
            if any((r.extra or {}).get("official") for r in stored):
                kept[edition] = stored
        to_write = [r for r in records if not (r.system == "ccf" and r.edition in kept)]
        results = _write_records(to_write, home)
        kept_edition: str | None = None
        for edition, stored in kept.items():
            if kept_edition is None:
                kept_edition = edition
            results.insert(
                0,
                ImportResult(
                    system="ccf",
                    edition=edition,
                    path=str(_file_for("ccf", edition, home)),
                    count=0,
                    total=len(stored),
                    replaced=0,
                    sources=sorted({r.source for r in stored}),
                    license="; ".join(sorted({r.license for r in stored if r.license})) or None,
                    retrieved_at=max(r.retrieved_at for r in stored),
                ),
            )
        return results, kept_edition


async def import_ccf_file(
    data: bytes,
    *,
    client: httpx.AsyncClient | None,
    home: Path | None = None,
    openalex: bool = True,
    ccfddl: bool = True,
    api_key: str | None = None,
    mailto: str | None = None,
    delay_s: float = 1.0,
    openalex_base: str = OPENALEX_BASE,
    ccfddl_url: str = CCFDDL_ALLCONF_URL,
) -> CcfDownload:
    """Import the official CCF list from a PDF the user saved from the CCF site: the same parser,
    reconciliation and stored result as :func:`download_ccf`, with the note that the file came from
    the user (its SHA-256 and the edition). www.ccf.org.cn is never contacted. ``client=None`` means
    no network: the list is stored with the ISSNs already on this computer, if any
    (``ccf_enrichment_skipped``). An edition other than :data:`CCF_EDITION` is stored as its own list
    without enrichment. Raises :class:`~orange_core.venues.errors.CcfFileRejected` when the file is
    not usable as the list; nothing is written then."""
    entries, edition, pinned = await asyncio.to_thread(_read_user_pdf, data)
    when = utcnow()
    sha = hashlib.sha256(data).hexdigest()
    source = CCF7_PDF_URL if pinned else f"pdf:sha256-{sha[:12]}"
    note = {"user_file": True, "pdf_sha256": sha}
    report = CcfReport(
        retrieved_at=when,
        pdf_url=CCF7_PDF_URL if pinned else None,
        pdf_sha256=sha,
        pdf_bytes=len(data),
        checksum_matches_pinned=pinned,
        user_file=True,
    )
    warnings: list[ImportWarning] = [
        _warning("ccf_from_file", edition=edition, sha256=sha, pinned="yes" if pinned else "no")
    ]
    fetched: list[RankRecord] = []
    if edition != CCF_EDITION:
        # the open data describes the 7th edition; merging it would damage the stored 7th-edition list
        warnings.append(_warning("ccf_file_edition", edition=edition))
    else:
        if not pinned:
            warnings.append(_warning("ccf_pdf_changed", sha256=sha))
        if client is None:
            warnings.append(_warning("ccf_enrichment_skipped"))
        else:
            report.hosts = [
                h
                for h, on in zip(("api.openalex.org", "ccfddl.com"), (openalex, ccfddl), strict=True)
                if on
            ]
            try:
                fetched = await collect_ccf_open_records(
                    client,
                    openalex=openalex,
                    ccfddl=ccfddl,
                    api_key=api_key,
                    mailto=mailto,
                    delay_s=delay_s,
                    openalex_base=openalex_base,
                    ccfddl_url=ccfddl_url,
                    retrieved_at=when,
                )
            except VenueImportError as exc:
                fetched = []
                warnings.append(_warning("ccf_enrichment_unavailable", reason=exc.message))
    return await _finish_official(
        entries,
        fetched,
        source=source,
        edition=edition,
        report=report,
        warnings=warnings,
        home=home,
        note=note,
    )


def _write_report(report: CcfReport, home: Path | None) -> None:
    path = report_path(home, report.edition)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
    except OSError as exc:  # the data is written; a missing report is not worth failing for
        log.warning("cannot write %s: %s", path, exc)


def read_report(home: Path | None = None, edition: str = CCF_EDITION) -> CcfReport | None:
    try:
        return CcfReport.model_validate_json(report_path(home, edition).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def entries_from_mapping(rows: Iterable[Mapping[str, Any]]) -> list[CcfEntry]:
    """Test / tooling helper: entries from plain dicts."""
    return [CcfEntry.model_validate(dict(r)) for r in rows]
