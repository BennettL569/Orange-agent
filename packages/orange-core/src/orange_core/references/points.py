"""The published works a research point names, as canonical work keys.

Shared by the writing package (:mod:`orange_core.papers.pack`: which of them are in the library) and
:meth:`orange_core.references.service.ReferenceService.add_from_points` (bring them into the library).
"""

from __future__ import annotations

import re

from orange_core.literature.identifiers import make_key, parse_identifier, parse_key
from orange_core.literature.library import LibraryEntry
from orange_core.points.model import ResearchPoint

__all__ = ["canonical_key", "entry_keys", "point_work_keys"]

#: A work key quoted in score evidence (``doi:10.1/x``, ``arxiv:1706.03762``, ``pmid:…``, ``openreview:…`` …).
KEY_RE = re.compile(r"\b(?:doi|arxiv|openalex|dblp|pmid|openreview):[^\s\]\)\[,;]+", re.IGNORECASE)


def canonical_key(raw: str) -> str | None:
    """``scheme:value`` in canonical form (``doi:10.1/X`` → ``doi:10.1/x``); ``None`` if not a key."""
    try:
        scheme, value = parse_key(raw)
    except Exception:
        return None
    return f"{scheme.value}:{value}"


def point_work_keys(point: ResearchPoint) -> dict[str, str]:
    """Canonical work keys a point names → the title it gives them (closest work, refutation, score
    evidence, papers the user gave), in that order. The papers the user gave are the identifiers among
    them and the works their card draft resolved them to (``user_inputs.references``: titles and PDFs
    included)."""
    keys: dict[str, str] = {}

    def add(raw: str, title: str = "") -> None:
        key = canonical_key(raw)
        if key and key not in keys:
            keys[key] = title

    for work in point.closest_work:
        add(work.key, work.title)
    if point.refuted_by is not None:
        add(point.refuted_by.key, point.refuted_by.title)
    for score in point.scores.values():
        for item in score.evidence:
            for match in KEY_RE.findall(item):
                add(match)
    if point.user_inputs is not None:
        for paper in point.user_inputs.papers:
            parsed = parse_identifier(paper)
            if parsed is not None:
                try:
                    add(make_key(parsed[0], parsed[1]))
                except Exception:
                    continue
        for ref in point.user_inputs.references:
            if ref.work is not None:
                add(ref.work.key, ref.work.title)
    return keys


def point_work_years(point: ResearchPoint) -> dict[str, int]:
    """Canonical key → the year the point's closest work / refutation / resolved references give (for
    verification)."""
    years: dict[str, int] = {}
    refs = [*point.closest_work, *([point.refuted_by] if point.refuted_by is not None else [])]
    if point.user_inputs is not None:
        refs += [r.work for r in point.user_inputs.references if r.work is not None]
    for ref in refs:
        key = canonical_key(ref.key)
        if key and ref.year and key not in years:
            years[key] = ref.year
    return years


def entry_keys(entry: LibraryEntry) -> set[str]:
    """Canonical keys a library entry is known by (its key, DOI, arXiv id …)."""
    keys: set[str] = set()
    if entry.key:
        key = canonical_key(entry.key)
        if key:
            keys.add(key)
    work = entry.to_work()
    if work is not None:
        for alias in work.aliases():
            key = canonical_key(alias)
            if key:
                keys.add(key)
    return keys
