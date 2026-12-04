"""DOAJ journal list (plan D9: "DOAJ CC BY-SA 4.0"): which journals are in the Directory of Open Access
Journals, with ISSNs, APC and licence facts.

Downloaded only on an explicit user action (``orange venue download doaj``, the web button) from
:data:`DOAJ_CSV_URL` (a redirect to DOAJ's current export, about 25 MB), streamed with a size cap and
stored as system ``doaj``, tier ``listed``, edition = the download date. A new download replaces the
previous one. The metadata is CC BY-SA 4.0: wherever it is shown, Orange shows the attribution
``venues.attribution.doaj`` ("Data: DOAJ (doaj.org), CC BY-SA 4.0").

The CSV header (verified 2026-12-04) starts ``Journal title,Journal URL,URL in DOAJ,…,Journal ISSN (print
version),Journal EISSN (online version),…,Languages in which the journal accepts manuscripts,Publisher,…,
Journal license,…,APC,APC information URL,APC amount,…``.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from orange_core.clock import utcnow
from orange_core.venues.errors import VenueImportError
from orange_core.venues.importers import (
    _CACHE,
    ImportResult,
    RankRecord,
    edition_slug,
    imports_dir,
    imports_lock,
    write_records,
)
from orange_core.venues.schema import VenueType, normalize_issn

__all__ = [
    "DOAJ_CSV_URL",
    "DOAJ_HOSTS",
    "DOAJ_LICENSE",
    "MAX_DOAJ_BYTES",
    "download_doaj",
    "records_from_doaj_csv",
]

DOAJ_CSV_URL = "https://doaj.org/csv"
DOAJ_HOSTS = ("doaj.org", "doaj-live-journal-csv.s3.amazonaws.com")
DOAJ_LICENSE = "CC BY-SA 4.0 (DOAJ; attribution + share-alike)"
MAX_DOAJ_BYTES = 100 * 1024 * 1024

_COLUMNS = {
    "name": ("Journal title",),
    "issn": ("Journal ISSN (print version)",),
    "eissn": ("Journal EISSN (online version)",),
    "doaj_url": ("URL in DOAJ",),
    "url": ("Journal URL",),
    "publisher": ("Publisher",),
    "languages": ("Languages in which the journal accepts manuscripts",),
    "journal_license": ("Journal license",),
    "apc": ("APC",),
    "apc_amount": ("APC amount",),
}


def _index(header: list[str]) -> dict[str, int]:
    norm = {h.strip().casefold(): i for i, h in enumerate(header)}
    out: dict[str, int] = {}
    for key, names in _COLUMNS.items():
        for name in names:
            if name.casefold() in norm:
                out[key] = norm[name.casefold()]
                break
    return out


def records_from_doaj_csv(
    data: bytes | str, *, retrieved_at: datetime | None = None, source_url: str = DOAJ_CSV_URL
) -> list[RankRecord]:
    """Records of the DOAJ journal CSV (rows without a title or any ISSN are skipped)."""
    text = data.decode("utf-8-sig", "replace") if isinstance(data, bytes) else data.lstrip("﻿")
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise VenueImportError("the DOAJ file is empty") from None
    cols = _index(header)
    if "name" not in cols or not ({"issn", "eissn"} & set(cols)):
        raise VenueImportError(
            "the DOAJ file does not have the expected columns", details={"header": header[:12]}
        )
    when = retrieved_at or utcnow()
    edition = when.date().isoformat()
    records: list[RankRecord] = []

    def cell(row: list[str], key: str) -> str:
        i = cols.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    for row in reader:
        name = cell(row, "name")
        issn = normalize_issn(cell(row, "issn")) if cell(row, "issn") else None
        eissn = normalize_issn(cell(row, "eissn")) if cell(row, "eissn") else None
        if not name or not (issn or eissn):
            continue
        extra: dict[str, Any] = {
            k: v
            for k in ("doaj_url", "url", "publisher", "journal_license", "apc_amount")
            if (v := cell(row, k))
        }
        if apc := cell(row, "apc"):
            extra["apc"] = apc.casefold() == "yes"
        if languages := cell(row, "languages"):
            extra["languages"] = [x.strip() for x in languages.split(",") if x.strip()][:10]
        records.append(
            RankRecord(
                name=name,
                issn=issn,
                eissn=eissn,
                system="doaj",
                tier="listed",
                edition=edition,
                source=source_url,
                retrieved_at=when,
                license=DOAJ_LICENSE,
                venue_type=VenueType.JOURNAL,
                extra=extra,
            )
        )
    if not records:
        raise VenueImportError("the DOAJ file has no journals")
    return records


async def _download(client: httpx.AsyncClient, url: str, limit: int) -> bytes:
    try:
        async with client.stream("GET", url) as response:
            if response.status_code >= 400:
                raise VenueImportError(f"{url} returned HTTP {response.status_code}", details={"url": url})
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise VenueImportError(f"{url} is larger than {limit} bytes", details={"url": url})
            buf = bytearray()
            async for part in response.aiter_bytes():
                buf.extend(part)
                if len(buf) > limit:
                    raise VenueImportError(f"{url} is larger than {limit} bytes", details={"url": url})
            return bytes(buf)
    except httpx.HTTPError as exc:
        raise VenueImportError(f"request to {url} failed: {exc}", details={"url": url}) from exc


async def download_doaj(
    client: httpx.AsyncClient,
    *,
    home: Path | None = None,
    url: str = DOAJ_CSV_URL,
    max_bytes: int = MAX_DOAJ_BYTES,
) -> list[ImportResult]:
    """Download the DOAJ journal CSV and store it, replacing earlier DOAJ downloads. ``client`` must
    follow redirects (DOAJ redirects to its current export)."""
    data = await _download(client, url, max_bytes)
    records = records_from_doaj_csv(data, source_url=url)
    results = write_records(records, home=home)
    keep = {f"doaj-{edition_slug(r.edition)}.jsonl" for r in results}
    with imports_lock(home):
        for old in imports_dir(home).glob("doaj-*.jsonl"):
            if old.name not in keep:
                old.unlink(missing_ok=True)
        _CACHE.clear()
    return results


def doaj_facts(record: RankRecord) -> Mapping[str, Any]:
    """The DOAJ facts of one record for display (APC, licence, languages, DOAJ page)."""
    extra = record.extra or {}
    return {
        "doaj_url": extra.get("doaj_url"),
        "apc": extra.get("apc"),
        "apc_amount": extra.get("apc_amount"),
        "journal_license": extra.get("journal_license"),
        "languages": extra.get("languages") or [],
        "edition": record.edition,
    }
