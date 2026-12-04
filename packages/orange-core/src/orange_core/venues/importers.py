"""Rank-list imports and lookups (plan D9).

Records live in ``~/.orange/venues/imports/<system>-<edition>.jsonl`` — one :class:`RankRecord` per
line, each carrying ``source``, ``edition``, ``retrieved_at`` and ``license``. A file may hold records
from several sources (e.g. CCF journals from OpenAlex and CCF conferences from ccf-deadlines); a
re-import replaces only the records of the same ``source``.

Importers:

* :func:`import_csv` — generic CSV for licensed lists the user exports (JCR, 中科院分区, 新锐, SCI, EI,
  北大核心, CSCD, …). Columns ``name, issn, eissn, system, tier, edition, source`` (common English and
  Chinese header spellings are recognised, including the JCR export layout with ``Category``,
  ``Edition`` = SCIE/SSCI and ``JIF Quartile``); UTF-8 with or without BOM, UTF-16 with BOM,
  GBK/GB18030 fallback. JCR imports always carry a "data year vs release year" warning. Records
  without an explicit licence get the system's registered licence.
* :func:`records_from_openalex_sources` / :func:`ccf_lists_from_openalex` — CCF journals from
  OpenAlex ``/sources?filter=listed_in:ccf-a`` pages and ``/source-lists`` metadata (CC0).
* :func:`records_from_ccfddl` — CCF (and CORE) conference ranks from a ccf-deadlines ``allconf.json``
  list or a ``conference/<SUB>/<name>.yml`` file (MIT).
* :func:`download_ccf` — thin async downloader over an injected ``httpx.AsyncClient``.

:func:`lookup_rank` finds every imported rank of a journal / conference by ISSN or name.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import BaseModel, Field, ValidationError

from orange_core.clock import utcnow
from orange_core.venues.errors import InvalidTier, VenueImportError
from orange_core.venues.schema import VenueType, issn_checksum_ok, normalize_issn
from orange_core.venues.systems import SYSTEMS, canonical_system_id, get_system, normalize_tier, tier_index

__all__ = [
    "CCFDDL_ALLCONF_URL",
    "CCFDDL_LICENSE",
    "CCF_EDITION",
    "OPENALEX_BASE",
    "OPENALEX_LICENSE",
    "ImportResult",
    "ImportSummary",
    "ImportWarning",
    "OpenAlexList",
    "RankRecord",
    "ccf_lists_from_openalex",
    "collect_ccf_open_records",
    "download_ccf",
    "edition_slug",
    "import_csv",
    "imports_dir",
    "imports_lock",
    "list_imports",
    "lookup_rank",
    "read_records",
    "records_from_ccfddl",
    "records_from_openalex_sources",
    "write_records",
]

log = logging.getLogger(__name__)

OPENALEX_BASE = "https://api.openalex.org"
OPENALEX_LICENSE = "CC0-1.0"
CCFDDL_ALLCONF_URL = "https://ccfddl.com/conference/allconf.json"
CCFDDL_LICENSE = "MIT"
CCF_EDITION = "7th-2026"  # CCF recommended list, 7th edition (2026)
CCFDDL_CORE_EDITION = "ccfddl"  # CORE ranks as carried by ccf-deadlines (CORE edition not stated there)


class RankRecord(BaseModel):
    """One venue's tier in one evaluation system, with provenance."""

    name: str
    issn: str | None = None
    eissn: str | None = None
    abbr: str | None = None
    system: str
    tier: str
    edition: str
    source: str
    retrieved_at: datetime
    license: str | None = None
    venue_type: VenueType | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class ImportWarning(BaseModel):
    """A non-fatal import finding. ``message`` is English; use :meth:`text` for other locales."""

    code: str
    row: int | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    message: str = ""

    def text(self, locale: str | None = None) -> str:
        from orange_core.i18n import t

        return t(f"venues.import.{self.code}", locale, **self.params)


def _warning(code: str, *, at: int | None = None, **params: Any) -> ImportWarning:
    from orange_core.i18n import t

    return ImportWarning(code=code, row=at, params=params, message=t(f"venues.import.{code}", "en", **params))


class ImportResult(BaseModel):
    """What one import wrote for one ``(system, edition)`` file."""

    system: str
    edition: str
    path: str
    count: int  # records written by this import
    total: int  # records in the file after the import
    replaced: int = 0  # records of the same source(s) that this import replaced
    sources: list[str] = Field(default_factory=list)
    license: str | None = None
    retrieved_at: datetime
    warnings: list[ImportWarning] = Field(default_factory=list)
    skipped: int = 0


class OpenAlexList(BaseModel):
    """Metadata of one OpenAlex source list (``/source-lists``)."""

    id: str  # e.g. "ccf-a"
    display_name: str = ""
    list_version: str | None = None
    sources_count: int | None = None
    sources_api_url: str | None = None
    edition: str = CCF_EDITION


# --------------------------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------------------------


def imports_dir(home: Path | None = None) -> Path:
    """``<ORANGE_HOME>/venues/imports`` (not created)."""
    if home is None:
        from orange_core.paths import orange_home

        home = orange_home()
    return Path(home) / "venues" / "imports"


def edition_slug(edition: str) -> str:
    """File-name-safe edition label (``"JCR 2025"`` → ``"jcr-2025"``)."""
    slug = re.sub(r"[^a-z0-9]+", "-", edition.strip().lower()).strip("-")
    return slug or "unknown"


def _file_for(system: str, edition: str, home: Path | None) -> Path:
    return imports_dir(home) / f"{system}-{edition_slug(edition)}.jsonl"


def read_records(path: Path) -> list[RankRecord]:
    """Records of one imports file (invalid lines are logged and skipped)."""
    records: list[RankRecord] = []
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return records
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(RankRecord.model_validate_json(line))
        except ValidationError as exc:
            log.warning("%s:%d: invalid rank record skipped (%s)", path, lineno, exc.error_count())
    return records


def _atomic_write(path: Path, lines: Iterable[str]) -> None:
    from orange_core.paths import ensure_private_dir

    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            for line in lines:
                fh.write(line + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    _CACHE.clear()


def imports_lock(home: Path | None = None) -> Any:
    """Inter-process lock of the imports folder (an import from the CLI and one from the server may
    run at the same time; each read-merge-write of a file must not interleave)."""
    import filelock

    from orange_core.paths import ensure_private_dir

    root = imports_dir(home)
    ensure_private_dir(root)
    return filelock.FileLock(str(root / ".imports.lock"), timeout=30)


def write_records(records: Sequence[RankRecord], *, home: Path | None = None) -> list[ImportResult]:
    """Write ``records`` grouped by ``(system, edition)``; existing records with the same ``source``
    in the same file are replaced, records of other sources are kept. Holds :func:`imports_lock`."""
    with imports_lock(home):
        return _write_records(records, home)


def _write_records(records: Sequence[RankRecord], home: Path | None) -> list[ImportResult]:
    groups: dict[tuple[str, str], list[RankRecord]] = {}
    for rec in records:
        groups.setdefault((rec.system, rec.edition), []).append(rec)
    results: list[ImportResult] = []
    for (system, edition), recs in groups.items():
        path = _file_for(system, edition, home)
        sources = sorted({r.source for r in recs})
        existing = read_records(path)
        kept = [r for r in existing if r.source not in sources]
        merged = [*kept, *recs]
        _atomic_write(path, (r.model_dump_json(exclude_defaults=False) for r in merged))
        licenses = sorted({r.license for r in recs if r.license})
        results.append(
            ImportResult(
                system=system,
                edition=edition,
                path=str(path),
                count=len(recs),
                total=len(merged),
                replaced=len(existing) - len(kept),
                sources=sources,
                license="; ".join(licenses) or None,
                retrieved_at=max(r.retrieved_at for r in recs),
            )
        )
    return results


class ImportSummary(BaseModel):
    system: str
    edition: str
    path: str
    count: int
    sources: list[str]


def list_imports(home: Path | None = None) -> list[ImportSummary]:
    """Every imports file with its record count."""
    out: list[ImportSummary] = []
    root = imports_dir(home)
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.jsonl")):
        records = _cached_records(path)
        if not records:
            continue
        out.append(
            ImportSummary(
                system=records[0].system,
                edition=records[0].edition,
                path=str(path),
                count=len(records),
                sources=sorted({r.source for r in records}),
            )
        )
    return out


# --------------------------------------------------------------------------------------------
# lookup
# --------------------------------------------------------------------------------------------

_CACHE: dict[Path, tuple[float, int, list[RankRecord]]] = {}


def _cached_records(path: Path) -> list[RankRecord]:
    try:
        st = path.stat()
    except FileNotFoundError:
        _CACHE.pop(path, None)
        return []
    cached = _CACHE.get(path)
    if cached is not None and cached[0] == st.st_mtime and cached[1] == st.st_size:
        return cached[2]
    records = read_records(path)
    _CACHE[path] = (st.st_mtime, st.st_size, records)
    return records


_NAME_STRIP_RE = re.compile(r"[^\w]+", re.UNICODE)


def _name_key(name: str) -> str:
    text = name.casefold().replace("&", " and ")
    text = _NAME_STRIP_RE.sub(" ", text).strip()
    if text.startswith("the "):
        text = text[4:]
    return re.sub(r"\s+", " ", text)


def lookup_rank(
    query: str, *, home: Path | None = None, systems: Iterable[str] | None = None
) -> list[RankRecord]:
    """All imported ranks for a journal / conference, by ISSN (either print or electronic) or by name /
    abbreviation (case-, punctuation- and leading-"The"-insensitive). Sorted by system, then edition,
    then tier (best first)."""
    root = imports_dir(home)
    if not root.is_dir() or not query.strip():
        return []
    wanted = set(systems) if systems is not None else None
    issn = normalize_issn(query)
    key = _name_key(query)
    hits: list[RankRecord] = []
    for path in sorted(root.glob("*.jsonl")):
        for rec in _cached_records(path):
            if wanted is not None and rec.system not in wanted:
                continue
            if issn is not None:
                if issn in (rec.issn, rec.eissn):
                    hits.append(rec)
            elif key and (_name_key(rec.name) == key or (rec.abbr and _name_key(rec.abbr) == key)):
                hits.append(rec)

    def order(rec: RankRecord) -> tuple[str, str, int]:
        try:
            idx = tier_index(rec.system, rec.tier) if rec.system in SYSTEMS else 99
        except InvalidTier:
            idx = 99
        return (rec.system, rec.edition, idx)

    return sorted(hits, key=order)


# --------------------------------------------------------------------------------------------
# CSV
# --------------------------------------------------------------------------------------------

_HEADER_ALIASES: dict[str, str] = {
    # name
    "name": "name",
    "title": "name",
    "journal": "name",
    "journalname": "name",
    "journaltitle": "name",
    "fulljournaltitle": "name",
    "sourcetitle": "name",
    "venue": "name",
    "期刊名称": "name",
    "期刊名": "name",
    "刊名": "name",
    "名称": "name",
    "期刊": "name",
    # issn
    "issn": "issn",
    "printissn": "issn",
    "pissn": "issn",
    "eissn": "eissn",
    "electronicissn": "eissn",
    "onlineissn": "eissn",
    # abbreviation
    "abbr": "abbr",
    "abbreviation": "abbr",
    "isoabbreviation": "abbr",
    "jcrabbreviation": "abbr",
    "简称": "abbr",
    "缩写": "abbr",
    # system / tier / edition / source
    "system": "system",
    "评价体系": "system",
    "体系": "system",
    "tier": "tier",
    "rank": "tier",
    "zone": "tier",
    "分区": "tier",
    "等级": "tier",
    "级别": "tier",
    "edition": "edition",
    "version": "edition",
    "year": "edition",
    "版本": "edition",
    "年份": "edition",
    "source": "source",
    "url": "source",
    "来源": "source",
    "type": "venue_type",
    "venuetype": "venue_type",
    "类型": "venue_type",
    # kept in ``extra`` only (JCR "Category" is the subject category, never the tier)
    "category": "category",
    "subjectcategory": "category",
    "webofsciencecategories": "category",
    "学科": "category",
    "学科分类": "category",
    # 中科院 / 新锐 exports
    "中科院分区": "tier",
    "大类分区": "tier",
}
# Quartile columns ("JIF Quartile", "Quartile", "IF Quartile(2024)", "JCR分区") beat generic tier
# columns ("Rank", "Tier", "分区") when a file has both.
_QUARTILE_HEADER_RE = re.compile(r"^(?:jif|if|jcr)?(?:quartile|分区)\d*$")
_TIER_PRIORITY_QUARTILE = 0
_TIER_PRIORITY_GENERIC = 1
_JCR_INDEX_EDITIONS = frozenset({"scie", "sci", "ssci", "esci", "ahci", "a&hci"})
_SYSTEM_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_UNKNOWN_LICENSE = "unknown (user import)"


def _norm_header(value: str) -> str:
    return re.sub(r"[\s_\-./()（）]+", "", value.strip().lstrip("\ufeff").casefold())


def _header_field(header: str) -> tuple[str | None, int]:
    """``(field, priority)`` for one header cell (lower priority wins when several columns map to
    the same field)."""
    norm = _norm_header(header)
    if _QUARTILE_HEADER_RE.match(norm) and norm not in ("分区",):
        return "tier", _TIER_PRIORITY_QUARTILE
    field = _HEADER_ALIASES.get(norm)
    return field, (_TIER_PRIORITY_GENERIC if field == "tier" else 0)


def _detect_delimiter(text: str) -> str:
    """Delimiter of the header line: the candidate that yields the most recognised columns (ties →
    comma, then tab, then semicolon). More robust than ``csv.Sniffer`` on names with punctuation."""
    first = text.split("\n", 1)[0]
    best, best_score = ",", -1
    for delimiter in (",", "\t", ";"):
        try:
            cells = next(csv.reader([first], delimiter=delimiter))
        except (csv.Error, StopIteration):
            continue
        score = sum(1 for c in cells if _header_field(c)[0] is not None)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def _decode(raw: bytes) -> tuple[str, str]:
    """Decode CSV bytes: UTF-16 (BOM), UTF-8 (BOM optional), else GB18030 (a superset of GBK)."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030"), "gbk"
    except UnicodeDecodeError as exc:
        raise VenueImportError("the file is neither UTF-8 nor GBK text", details={"error": str(exc)}) from exc


def _venue_type(value: Any) -> VenueType | None:
    text = str(value or "").strip().casefold()
    if text in ("conference", "conf", "会议", "c"):
        return VenueType.CONFERENCE
    if text in ("journal", "j", "期刊"):
        return VenueType.JOURNAL
    return None


def _system_id(value: str) -> str:
    return canonical_system_id(value)


def import_csv(
    source_file: Path | str | bytes,
    *,
    system: str | None = None,
    edition: str | None = None,
    source: str | None = None,
    license: str | None = None,
    venue_type: VenueType | str | None = None,
    home: Path | None = None,
) -> list[ImportResult]:
    """Import a ranking CSV into ``<ORANGE_HOME>/venues/imports``; returns one result per file written.

    ``system`` / ``source`` fill empty cells (and columns that are absent). An explicit ``edition``
    wins over an ``Edition`` column (JCR exports use that column for SCIE / SSCI, which is stored in
    ``extra["index"]`` instead); without it the column is used. Rows without a name, system, tier or
    edition are skipped with a warning; tiers are normalised and validated for known systems (system
    aliases such as ``cas`` → ``cas2025`` are resolved); unknown systems are accepted (custom lists)
    with a warning. ISSNs are normalised; malformed ones are dropped and check-digit mismatches kept,
    both with a warning. ``license`` defaults to the system's registered licence (``"unknown (user
    import)"`` for custom systems). Byte uploads without ``source`` get a content-derived source
    (``csv:upload-<sha256 prefix>``) so two different uploads never replace each other.
    """
    warnings: list[ImportWarning] = []
    if isinstance(source_file, bytes):
        raw = source_file
        label = f"upload-{hashlib.sha256(raw).hexdigest()[:12]}"
    else:
        path = Path(source_file)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise VenueImportError(f"cannot read {path}: {exc}", details={"path": str(path)}) from exc
        label = path.name
    default_type: VenueType | None = None
    if venue_type is not None:
        try:
            default_type = VenueType(getattr(venue_type, "value", venue_type))
        except ValueError:
            raise VenueImportError(
                f"invalid venue type {venue_type!r}",
                details={"venue_type": str(venue_type), "allowed": [v.value for v in VenueType]},
            ) from None
    text, encoding = _decode(raw)
    if encoding == "gbk":
        warnings.append(_warning("encoding_fallback", encoding="GBK"))
    reader = csv.reader(io.StringIO(text), delimiter=_detect_delimiter(text))
    try:
        header = next(reader)
    except StopIteration:
        raise VenueImportError("the CSV file is empty", details={"file": label}) from None
    mapped = [_header_field(h) for h in header]
    # column indexes per field, best priority first, then left to right
    by_field: dict[str, list[int]] = {}
    for index, (field, _prio) in sorted(enumerate(mapped), key=lambda it: (it[1][1], it[0])):
        if field is not None:
            by_field.setdefault(field, []).append(index)
    if "name" not in by_field:
        raise VenueImportError("the CSV file has no name column", details={"file": label, "header": header})
    retrieved_at = utcnow()
    default_source = source or f"csv:{label}"
    records: list[RankRecord] = []
    skipped = 0
    unknown_systems: set[str] = set()
    for rowno, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue
        cells: dict[str, str] = {}
        for field, indexes in by_field.items():
            for index in indexes:
                if index < len(row) and row[index].strip():
                    cells[field] = row[index].strip()
                    break
        name = cells.get("name")
        sys_id = _system_id(cells.get("system") or system or "")
        tier_raw = cells.get("tier")
        extra: dict[str, Any] = {}
        column_edition = cells.get("edition")
        if sys_id == "jcr" and column_edition and column_edition.casefold() in _JCR_INDEX_EDITIONS:
            extra["index"] = column_edition.upper()
            column_edition = None
        ed = edition or column_edition
        if cells.get("category"):
            extra["category"] = cells["category"]
        missing = [
            k for k, v in (("name", name), ("system", sys_id), ("tier", tier_raw), ("edition", ed)) if not v
        ]
        if missing:
            warnings.append(_warning("missing_field", at=rowno, row=rowno, fields=", ".join(missing)))
            skipped += 1
            continue
        assert name is not None and tier_raw is not None and ed is not None
        if sys_id in SYSTEMS:
            try:
                tier = normalize_tier(sys_id, tier_raw)
            except InvalidTier:
                warnings.append(_warning("invalid_tier", at=rowno, row=rowno, tier=tier_raw, system=sys_id))
                skipped += 1
                continue
        elif _SYSTEM_RE.match(sys_id):
            tier = tier_raw
            if sys_id not in unknown_systems:
                unknown_systems.add(sys_id)
                warnings.append(_warning("unknown_system", system=sys_id))
        else:
            warnings.append(_warning("invalid_system", at=rowno, row=rowno, system=sys_id))
            skipped += 1
            continue
        issns: dict[str, str | None] = {}
        for field in ("issn", "eissn"):
            value = cells.get(field)
            norm = normalize_issn(value) if value else None
            if value and norm is None:
                warnings.append(_warning("bad_issn", at=rowno, row=rowno, issn=value))
            elif norm is not None and not issn_checksum_ok(norm):
                warnings.append(_warning("issn_checksum", at=rowno, row=rowno, issn=norm))
            issns[field] = norm
        registered = SYSTEMS[sys_id].license if sys_id in SYSTEMS else None
        records.append(
            RankRecord(
                name=name,
                issn=issns["issn"],
                eissn=issns["eissn"],
                abbr=cells.get("abbr"),
                system=sys_id,
                tier=tier,
                edition=ed,
                source=cells.get("source") or default_source,
                retrieved_at=retrieved_at,
                license=license or registered or _UNKNOWN_LICENSE,
                venue_type=_venue_type(cells.get("venue_type")) or default_type,
                extra=extra,
            )
        )
    for sys_id, ed in sorted({(r.system, r.edition) for r in records}):
        if sys_id == "jcr":
            warnings.append(_warning("jcr_year_warning", system="jcr", edition=ed))
    if not records:
        details: dict[str, Any] = {
            "file": label,
            "skipped": skipped,
            "warnings": [w.model_dump() for w in warnings[:20]],
        }
        if edition is None and any("edition" in str(w.params.get("fields", "")) for w in warnings):
            details["hint"] = "edition"  # the file has no edition column: pass one (--edition / the form field)
        if system is None and any("system" in str(w.params.get("fields", "")) for w in warnings):
            details["hint_system"] = "system"
        raise VenueImportError("no valid rows in the CSV file", details=details)
    results = write_records(records, home=home)
    for result in results:
        result.warnings = [
            w
            for w in warnings
            if w.code != "jcr_year_warning"
            or (w.params.get("system") == result.system and w.params.get("edition") == result.edition)
        ]
        result.skipped = skipped
    return results


# --------------------------------------------------------------------------------------------
# OpenAlex (CCF journals)
# --------------------------------------------------------------------------------------------

_EDITION_RE = re.compile(r"(\d+)(st|nd|rd|th) edition \((\d{4})\)", re.IGNORECASE)
_CCF_LIST_RE = re.compile(r"^ccf-([abc])$")


def _list_items(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, Mapping):
        items = payload.get("results", [])
    else:
        items = payload
    if not isinstance(items, list):
        raise VenueImportError("unexpected OpenAlex payload (no result list)")
    return [x for x in items if isinstance(x, Mapping)]


def ccf_lists_from_openalex(payload: Any) -> dict[str, OpenAlexList]:
    """CCF journal lists from a ``/source-lists`` response (a list or ``{"results": [...]}``),
    keyed by tier (``"A"``, ``"B"``, ``"C"``)."""
    out: dict[str, OpenAlexList] = {}
    for item in _list_items(payload):
        list_id = str(item.get("id", "")).rstrip("/").rsplit("/", 1)[-1]
        m = _CCF_LIST_RE.match(list_id)
        if not m:
            continue
        edition = CCF_EDITION
        em = _EDITION_RE.search(str(item.get("description", "")))
        if em:
            edition = f"{em.group(1)}{em.group(2).lower()}-{em.group(3)}"
        out[m.group(1).upper()] = OpenAlexList(
            id=list_id,
            display_name=str(item.get("display_name", "")),
            list_version=item.get("list_version"),
            sources_count=item.get("sources_count"),
            sources_api_url=item.get("sources_api_url"),
            edition=edition,
        )
    return out


def records_from_openalex_sources(
    payload: Any,
    *,
    tier: str,
    list_meta: OpenAlexList | None = None,
    retrieved_at: datetime | None = None,
) -> list[RankRecord]:
    """CCF journal records from one page of ``/sources?filter=listed_in:ccf-<tier>``."""
    tier = normalize_tier("ccf", tier)
    list_id = f"ccf-{tier.lower()}"
    when = retrieved_at or utcnow()
    edition = list_meta.edition if list_meta else CCF_EDITION
    source_url = (
        list_meta.sources_api_url if list_meta else None
    ) or f"{OPENALEX_BASE}/sources?filter=listed_in:{list_id}"
    records: list[RankRecord] = []
    for item in _list_items(payload):
        listed = item.get("listed_in")
        if isinstance(listed, list) and list_id not in listed:
            continue
        name = str(item.get("display_name") or "").strip()
        if not name:
            continue
        issns = [n for n in (normalize_issn(x) for x in (item.get("issn") or [])) if n]
        issn_l = normalize_issn(item.get("issn_l"))
        primary = issn_l or (issns[0] if issns else None)
        others = [x for x in issns if x != primary]
        records.append(
            RankRecord(
                name=name,
                issn=primary,
                eissn=others[0] if others else None,
                system="ccf",
                tier=tier,
                edition=edition,
                source=source_url,
                retrieved_at=when,
                license=OPENALEX_LICENSE,
                venue_type=VenueType.JOURNAL,
                extra={
                    k: v
                    for k, v in {
                        "openalex_id": item.get("id"),
                        "publisher": item.get("host_organization_name"),
                        "list_version": list_meta.list_version if list_meta else None,
                    }.items()
                    if v
                },
            )
        )
    return records


# --------------------------------------------------------------------------------------------
# ccf-deadlines (CCF / CORE conferences)
# --------------------------------------------------------------------------------------------


def records_from_ccfddl(
    payload: Any,
    *,
    retrieved_at: datetime | None = None,
    source_url: str = CCFDDL_ALLCONF_URL,
    ccf_edition: str = CCF_EDITION,
    core_edition: str = CCFDDL_CORE_EDITION,
) -> list[RankRecord]:
    """Conference ranks from a ccf-deadlines payload: the ``allconf.json`` list (parsed or text) or a
    ``conference/<SUB>/<name>.yml`` document. ``rank.ccf`` A/B/C → system ``ccf``; ``rank.core``
    A*/A/B/C → system ``core``; ``N`` (not ranked) and unknown values are skipped."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    if isinstance(payload, str):
        try:
            payload = yaml.safe_load(payload)  # JSON is valid YAML
        except yaml.YAMLError as exc:
            raise VenueImportError(f"invalid ccf-deadlines payload: {exc}") from exc
    if isinstance(payload, Mapping):
        payload = [payload]
    if not isinstance(payload, list):
        raise VenueImportError("unexpected ccf-deadlines payload (expected a list of conferences)")
    when = retrieved_at or utcnow()
    records: list[RankRecord] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        abbr = str(item.get("title") or "").strip()
        name = str(item.get("description") or abbr).strip()
        if not name:
            continue
        rank = item.get("rank") if isinstance(item.get("rank"), Mapping) else {}
        extra = {k: item.get(k) for k in ("sub", "dblp", "conference_key") if item.get(k)}
        for system_id, edition in (("ccf", ccf_edition), ("core", core_edition)):
            raw = rank.get(system_id)
            if raw is None or str(raw).strip().upper() in ("", "N", "NONE"):
                continue
            try:
                tier = normalize_tier(system_id, raw)
            except InvalidTier:
                log.debug("ccf-deadlines: skipping %s rank %r of %s", system_id, raw, abbr)
                continue
            records.append(
                RankRecord(
                    name=name,
                    abbr=abbr or None,
                    system=system_id,
                    tier=tier,
                    edition=edition,
                    source=source_url,
                    retrieved_at=when,
                    license=CCFDDL_LICENSE,
                    venue_type=VenueType.CONFERENCE,
                    extra=dict(extra),
                )
            )
    return records


# --------------------------------------------------------------------------------------------
# downloader
# --------------------------------------------------------------------------------------------


async def _get_json(client: httpx.AsyncClient, url: str, params: Mapping[str, Any] | None = None) -> Any:
    try:
        response = await client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise VenueImportError(f"request to {url} failed: {exc}", details={"url": url}) from exc
    if response.status_code >= 400:
        details: dict[str, Any] = {"url": url, "status": response.status_code}
        if response.status_code == 401 and "openalex" in url:
            details["hint"] = "OpenAlex needs an API key for this request (paging past page 1 without a key)"
        if response.status_code == 429:
            details["retry_after"] = response.headers.get("Retry-After")
        raise VenueImportError(f"{url} returned HTTP {response.status_code}", details=details)
    try:
        return response.json()
    except ValueError as exc:
        raise VenueImportError(f"{url} did not return JSON", details={"url": url}) from exc


async def collect_ccf_open_records(
    client: httpx.AsyncClient,
    *,
    openalex: bool = True,
    ccfddl: bool = True,
    api_key: str | None = None,
    mailto: str | None = None,
    per_page: int = 100,
    max_pages: int = 10,
    delay_s: float = 1.0,
    openalex_base: str = OPENALEX_BASE,
    ccfddl_url: str = CCFDDL_ALLCONF_URL,
    retrieved_at: datetime | None = None,
) -> list[RankRecord]:
    """CCF ranks from the open sources (journals from OpenAlex, conferences + CORE from ccf-deadlines),
    not written. ``client`` is injected (User-Agent, proxies and timeouts are the caller's business);
    ``delay_s`` spaces requests politely. Raises :class:`VenueImportError` on HTTP errors."""
    when = retrieved_at or utcnow()
    common: dict[str, Any] = {}
    if api_key:
        common["api_key"] = api_key
    if mailto:
        common["mailto"] = mailto
    records: list[RankRecord] = []
    first = True

    async def pause() -> None:
        nonlocal first
        if not first and delay_s > 0:
            await asyncio.sleep(delay_s)
        first = False

    if openalex:
        await pause()
        lists = ccf_lists_from_openalex(
            await _get_json(client, f"{openalex_base}/source-lists", {**common, "per_page": 100})
        )
        for tier in ("A", "B", "C"):
            meta = lists.get(tier)
            list_id = f"ccf-{tier.lower()}"
            collected: list[RankRecord] = []
            for page in range(1, max_pages + 1):
                await pause()
                payload = await _get_json(
                    client,
                    f"{openalex_base}/sources",
                    {
                        **common,
                        "filter": f"listed_in:{list_id}",
                        "per_page": per_page,
                        "page": page,
                        "select": "id,display_name,issn_l,issn,type,host_organization_name,listed_in",
                    },
                )
                batch = records_from_openalex_sources(payload, tier=tier, list_meta=meta, retrieved_at=when)
                collected.extend(batch)
                count = payload.get("meta", {}).get("count") if isinstance(payload, Mapping) else None
                if not _list_items(payload) or (count is not None and page * per_page >= int(count)):
                    break
            records.extend(collected)
    if ccfddl:
        await pause()
        records.extend(
            records_from_ccfddl(await _get_json(client, ccfddl_url), retrieved_at=when, source_url=ccfddl_url)
        )
    for rec in records:
        get_system(rec.system)
    return records


async def download_ccf(
    client: httpx.AsyncClient,
    *,
    home: Path | None = None,
    openalex: bool = True,
    ccfddl: bool = True,
    api_key: str | None = None,
    mailto: str | None = None,
    per_page: int = 100,
    max_pages: int = 10,
    delay_s: float = 1.0,
    openalex_base: str = OPENALEX_BASE,
    ccfddl_url: str = CCFDDL_ALLCONF_URL,
) -> list[ImportResult]:
    """Download CCF ranks from the open sources only (:func:`collect_ccf_open_records`) and write them
    to the imports directory. The user-facing download (official PDF first, these sources as
    enrichment) is :func:`orange_core.venues.ccf.download_ccf`."""
    records = await collect_ccf_open_records(
        client,
        openalex=openalex,
        ccfddl=ccfddl,
        api_key=api_key,
        mailto=mailto,
        per_page=per_page,
        max_pages=max_pages,
        delay_s=delay_s,
        openalex_base=openalex_base,
        ccfddl_url=ccfddl_url,
    )
    if not records:
        raise VenueImportError("no CCF records were downloaded")
    return write_records(records, home=home)
