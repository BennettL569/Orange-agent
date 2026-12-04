"""Ranking-list data the user holds (plan D9 "用户导入", §5.4 item 1): one service used by the server
routes and, outside a workspace, by the CLI.

Imported lists live in ``<ORANGE_HOME>/venues/imports/<system>-<edition-slug>.jsonl`` (one
:class:`~orange_core.venues.importers.RankRecord` per line). They are the user's own data: Orange never
ships the CCF PDF, JCR / CAS tables, DOAJ or ccf-deadlines data; downloads are explicit user actions
(:mod:`orange_core.venues.ccf`, :mod:`orange_core.venues.doaj`).

* :func:`list_rank_lists` — every imported list with its count, sources, licences and attributions;
* :func:`import_rank_csv` — import a CSV export (JCR, CAS, a university list, …) and, in a workspace,
  record ``venue.imported`` (append-only, idempotent per file and time);
* :func:`save_downloaded` — store downloaded records the same way;
* :func:`remove_rank_list` — delete one list (the user's data; no event: imports are not per project);
* :func:`search_ranks` — ranks of a venue by ISSN / name / short name.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from orange_core.venues.errors import RankListNotFound
from orange_core.venues.importers import (
    ImportResult,
    RankRecord,
    _cached_records,
    import_csv,
    imports_dir,
    imports_lock,
    lookup_rank,
    write_records,
)
from orange_core.venues.ranks import attributions_for, sort_attributions
from orange_core.venues.systems import SYSTEMS

__all__ = [
    "RankListInfo",
    "import_rank_csv",
    "list_rank_lists",
    "record_results",
    "remove_rank_list",
    "save_downloaded",
    "search_ranks",
]

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*-[a-z0-9][a-z0-9-]*$")


class RankListInfo(BaseModel):
    """One imported ranking list (one file)."""

    key: str  # file stem ``<system>-<edition-slug>``: the id used to remove it
    system: str
    edition: str
    count: int
    sources: list[str] = Field(default_factory=list)
    licenses: list[str] = Field(default_factory=list)
    retrieved_at: datetime | None = None
    #: every ``venues.attribution.<key>`` the list's records need (a CCF list mixes the official PDF,
    #: OpenAlex and ccf-deadlines data), in display order
    attributions: list[str] = Field(default_factory=list)
    unconfirmed: int = (
        0  # records not confirmed by the official list (CCF: from ccf-deadlines / OpenAlex only)
    )
    custom: bool = False  # system not in the registry: its tiers cannot be ordered


def _info(path: Path, records: Sequence[RankRecord]) -> RankListInfo:
    first = records[0]
    attributions = {a for r in records for a in attributions_for(r)}
    return RankListInfo(
        key=path.stem,
        system=first.system,
        edition=first.edition,
        count=len(records),
        sources=sorted({r.source for r in records}),
        licenses=sorted({r.license for r in records if r.license}),
        retrieved_at=max(r.retrieved_at for r in records),
        attributions=sort_attributions(attributions),
        unconfirmed=sum(1 for r in records if (r.extra or {}).get("unconfirmed")),
        custom=first.system not in SYSTEMS,
    )


def list_rank_lists(home: Path | None = None) -> list[RankListInfo]:
    """Every non-empty imports file, sorted by key."""
    root = imports_dir(home)
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.glob("*.jsonl")):
        records = _cached_records(path)
        if records:
            out.append(_info(path, records))
    return out


def record_results(workspace: Any, results: Sequence[ImportResult], actor: Any = None) -> None:
    """Commit ``venue.imported`` for each result in ``workspace`` (no-op without a workspace)."""
    if workspace is None:
        return
    from orange_core.venues.events import record_import

    for result in results:
        record_import(workspace, result, actor=actor)


def import_rank_csv(
    source_file: Path | str | bytes,
    *,
    system: str | None = None,
    edition: str | None = None,
    source: str | None = None,
    license: str | None = None,
    venue_type: str | None = None,
    tier: str | None = None,
    home: Path | None = None,
    workspace: Any = None,
    actor: Any = None,
) -> list[ImportResult]:
    """:func:`~orange_core.venues.importers.import_csv` plus the ``venue.imported`` event in
    ``workspace`` (when given). Raises :class:`~orange_core.venues.errors.VenueImportError`."""
    results = import_csv(
        source_file,
        system=system,
        edition=edition,
        source=source,
        license=license,
        venue_type=venue_type,
        tier=tier,
        home=home,
    )
    record_results(workspace, results, actor)
    return results


def save_downloaded(
    records: Sequence[RankRecord], *, home: Path | None = None, workspace: Any = None, actor: Any = None
) -> list[ImportResult]:
    """Store downloaded records (replacing earlier records of the same source) and record the event."""
    results = write_records(records, home=home)
    record_results(workspace, results, actor)
    return results


def remove_rank_list(key: str, *, home: Path | None = None) -> RankListInfo:
    """Delete the imports file ``<key>.jsonl``; returns what was removed.
    Raises :class:`~orange_core.venues.errors.RankListNotFound` for an unknown or malformed key."""
    from orange_core.venues.importers import _CACHE

    if not _KEY_RE.match(key or ""):
        raise RankListNotFound(f"no imported ranking list {key!r}", details={"key": key})
    path = imports_dir(home) / f"{key}.jsonl"
    with imports_lock(home):
        records = _cached_records(path)
        if not path.is_file():
            raise RankListNotFound(f"no imported ranking list {key!r}", details={"key": key})
        info = _info(path, records) if records else RankListInfo(key=key, system="", edition="", count=0)
        path.unlink()
        _CACHE.clear()
        for side in (path.with_suffix(".report.json"),):
            side.unlink(missing_ok=True)
    return info


def search_ranks(
    query: str, *, systems: Sequence[str] | None = None, home: Path | None = None, limit: int = 50
) -> list[RankRecord]:
    """Imported ranks whose ISSN, name or short name match ``query`` (exact, case-insensitive)."""
    query = (query or "").strip()
    if not query:
        return []
    return lookup_rank(query, home=home, systems=list(systems) if systems else None)[:limit]
