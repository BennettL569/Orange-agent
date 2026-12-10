"""Freshness rules of retraction checks (plan §5.11 "撤稿检查", M1b; ``docs/dev/REFERENCES.md`` §3).

A library entry's retraction status is checked when it is verified; papers are written and submitted
much later. Before a paper is marked submittable the status of every cited work must be recent:

* :data:`RECHECK_AFTER` — automatic re-checks (``orange paper cite-check``, marking a paper submittable)
  skip entries checked more recently (Crossref answers are cached as long:
  :data:`~orange_core.literature.sources.crossref.RETRACTION_MAX_AGE`);
* :data:`GATE_MAX_AGE` — the submittable gate ``retractions_unchecked`` fails for a cited entry whose
  last *successful* check is older (or that was never checked).

Only works with a DOI that is not an arXiv DOI (Retraction Watch data is keyed by DOI; arXiv withdrawals
are not retractions of a publication) or with a PubMed id (PubMed's ``Retracted Publication`` flag, asked
through Europe PMC) can be checked.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from orange_core.clock import parse_ts, utcnow
from orange_core.literature.identifiers import is_arxiv_doi, normalize_doi, normalize_pmid
from orange_core.literature.library import LibraryEntry
from orange_core.literature.service import IssueCode, VerificationMethod

__all__ = [
    "GATE_MAX_AGE",
    "RECHECK_AFTER",
    "RetractionReport",
    "entry_doi",
    "entry_pmid",
    "needs_retraction_check",
    "retraction_checked_at",
    "retraction_fresh",
]

RECHECK_AFTER = timedelta(days=1)
GATE_MAX_AGE = timedelta(days=7)


class RetractionReport(BaseModel):
    """Outcome of :meth:`~orange_core.references.service.ReferenceService.recheck_retractions`."""

    checked: list[str] = Field(default_factory=list)
    """Citekeys whose status was asked for (successfully or not)."""
    skipped_fresh: list[str] = Field(default_factory=list)
    no_doi: list[str] = Field(default_factory=list)
    """Entries that cannot be checked (neither a PubMed id nor a DOI other than an arXiv DOI)."""
    missing: list[str] = Field(default_factory=list)
    """Asked-for citekeys that are not in the library."""
    newly_retracted: list[str] = Field(default_factory=list)
    retracted: list[str] = Field(default_factory=list)
    """Every checked entry that is retracted now (``newly_retracted`` included)."""
    unretracted: list[str] = Field(default_factory=list)
    """Entries stored as retracted that no service reports as retracted any more."""
    unknown: list[str] = Field(default_factory=list)
    """The services answered but none knows the work (no Retraction Watch data for the DOI, PubMed
    does not know the PMID)."""
    concerns: list[str] = Field(default_factory=list)
    """Entries with an expression of concern (a warning)."""
    errors: list[dict[str, str]] = Field(default_factory=list)
    """``{citekey, code}`` of checks that could not be made (stored status kept)."""
    offline: bool = False
    """``external_search = "off"``: only cached answers were used."""

    def event_data(self) -> dict[str, Any]:
        return {
            "checked": len(self.checked),
            "newly_retracted": list(self.newly_retracted),
            "unretracted": list(self.unretracted),
            "unknown": len(self.unknown),
            "errors": len(self.errors),
        }


def _stored_ids(entry: LibraryEntry) -> dict[str, Any]:
    custom = entry.csl.get("custom")
    meta = custom.get("orange", {}) if isinstance(custom, dict) else {}
    ids = meta.get("ids") if isinstance(meta, dict) else None
    return ids if isinstance(ids, dict) else {}


def entry_doi(entry: LibraryEntry) -> str | None:
    """The entry's DOI if it can be checked for retraction (``None`` for none or an arXiv DOI)."""
    raw = entry.csl.get("DOI") or _stored_ids(entry).get("doi")
    doi = normalize_doi(str(raw)) if raw else None
    if doi is None or is_arxiv_doi(doi):
        return None
    return doi


def entry_pmid(entry: LibraryEntry) -> str | None:
    """The entry's PubMed id (PubMed's retraction flag is asked through Europe PMC), if any."""
    raw = entry.csl.get("PMID") or _stored_ids(entry).get("pmid")
    return normalize_pmid(str(raw)) if raw else None


def needs_retraction_check(entry: LibraryEntry) -> bool:
    """The entry has something a retraction check can ask about: a DOI (not an arXiv DOI) or a PubMed
    id."""
    return entry_doi(entry) is not None or entry_pmid(entry) is not None


def _ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return parse_ts(value)
        except ValueError:
            return None
    return None


def retraction_checked_at(entry: LibraryEntry) -> datetime | None:
    """When the entry's retraction status was last determined successfully (``None``: never).

    The re-check's ``retraction.checked_at`` when there is one; for entries verified before re-checks
    existed, the time of the verification, unless it was a manual confirmation (no check) or its
    check failed (``retraction_unchecked`` with reason ``error`` / ``no_source``)."""
    if entry.retraction is not None:
        checked = _ts(entry.retraction.get("checked_at"))
        if checked is not None:
            return checked
    record = entry.verification
    if record is None or record.method is VerificationMethod.MANUAL or not record.exists:
        return None
    for issue in record.issues:
        if issue.code is IssueCode.RETRACTION_UNCHECKED and issue.details.get("reason") in (
            "error",
            "no_source",
        ):
            return None
    return record.checked_at


def retraction_fresh(
    entry: LibraryEntry, *, max_age: timedelta = GATE_MAX_AGE, now: datetime | None = None
) -> bool:
    """``True`` when the entry needs no check (no checkable DOI or PubMed id) or was checked within
    ``max_age``."""
    if not needs_retraction_check(entry):
        return True
    checked = retraction_checked_at(entry)
    return checked is not None and (now or utcnow()) - checked <= max_age
