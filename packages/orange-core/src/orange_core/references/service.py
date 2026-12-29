"""The reference library outside the writing job (``docs/dev/REFERENCES.md``).

:class:`ReferenceService` changes ``references/library.json`` on the user's behalf — add a known work
with verification, bring the works research points name into the library, confirm a work by hand, remove
one — re-checks retraction status, and fetches open-access full text. Every change records one
``reference.*`` event (:mod:`orange_core.references.events`). Network work is ``async``; the caller
closes the literature service it passed in.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import yaml

from orange_core.clock import format_ts, utcnow
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor, NewEvent
from orange_core.literature.errors import (
    InvalidIdentifier,
    LibraryEntryNotFound,
    LiteratureError,
    LookupUnsupported,
)
from orange_core.literature.identifiers import KeyScheme, make_key, normalize_arxiv_id, parse_identifier
from orange_core.literature.library import CITEKEY_RE, Library, LibraryEntry, retraction_check_failed
from orange_core.literature.model import Author, Work, WorkIds
from orange_core.literature.service import (
    IssueCode,
    LiteratureService,
    VerificationIssue,
    VerificationResult,
)
from orange_core.literature.sources.crossref import RETRACTION_MAX_AGE
from orange_core.references import events as rev
from orange_core.references.arxiv_source import unpack_eprint
from orange_core.references.download import Resolver, download
from orange_core.references.errors import (
    FulltextExists,
    FulltextFileLink,
    FulltextNotFound,
    FulltextNotPdf,
    FulltextRetracted,
    FulltextUnreadable,
    NoOpenAccess,
    ReferenceAlreadyVerified,
    ReferenceInputInvalid,
    ReferenceNotVerified,
    ReferenceRetracted,
    ReferencesError,
    ReferencesOffline,
    ReferenceTitleRequired,
    TooManyReferences,
)
from orange_core.references.fulltext import (
    ORIGIN_ARXIV_PDF,
    ORIGIN_ARXIV_SOURCE,
    ORIGIN_OA_PDF,
    atomic_write_text,
    file_stem,
    mark_retracted,
    move_into_place,
    parsed_document,
    remove_path,
)
from orange_core.references.latex import latex_to_markdown
from orange_core.references.points import canonical_key, entry_keys, point_work_keys, point_work_years
from orange_core.references.retractions import (
    RECHECK_AFTER,
    RetractionReport,
    entry_doi,
    entry_pmid,
    retraction_checked_at,
)
from orange_core.references.view import reference_json

if TYPE_CHECKING:
    from orange_core.config import AppConfig
    from orange_core.literature.http import RateLimiterRegistry
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_FULLTEXT_READ",
    "MAX_POINTS",
    "MAX_POINT_KEYS",
    "MIN_SOURCE_CHARS",
    "ReferenceService",
]

log = logging.getLogger(__name__)

MAX_POINTS = 20
MAX_POINT_KEYS = 100
MAX_PDF_BYTES = 64 * 1024 * 1024
MAX_EPRINT_BYTES = 50 * 1024 * 1024
MIN_SOURCE_CHARS = 1000
"""A LaTeX conversion shorter than this is not used (a PDF-only paper, a figure-only source …)."""
MAX_FULLTEXT_READ = 512 * 1024
MAX_NOTE = 500
STATUSES = ("all", "citable", "unverified", "retracted")


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text or None


def _normalize_point(raw: str) -> str:
    m = re.match(r"^[Pp]?0*(\d+)$", str(raw).strip())
    return f"P{int(m.group(1)):04d}" if m and int(m.group(1)) > 0 else str(raw).strip()


def _verification_json(result: VerificationResult | None) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "verified": result.verified,
        "exists": result.exists,
        "method": result.method.value,
        "score": result.score,
        "issues": [
            {"code": i.code.value, "blocking": i.blocking, "details": dict(i.details)} for i in result.issues
        ],
        "candidates": [_candidate(w) for w in result.candidates[:5]],
    }


def _candidate(work: Work) -> dict[str, Any]:
    return {
        "key": work.key,
        "title": work.title,
        "year": work.year,
        "authors": [a.display_name for a in work.authors[:5]],
    }


def _unresolved_openalex(key: str, exc: LookupUnsupported | None) -> VerificationResult:
    """The result for an ``openalex:`` id that could not be resolved: ``identifier_uncheckable`` when
    OpenAlex is not among the project's sources (the literature service's rule for an identifier no
    enabled source can look up), else ``not_found``."""
    if exc is not None:
        issue = VerificationIssue(
            code=IssueCode.IDENTIFIER_UNCHECKABLE,
            details={
                "identifier": key,
                "reason": str(exc.details.get("reason") or "disabled"),
                "source": str(exc.details.get("source") or "openalex"),
            },
        )
    else:
        issue = VerificationIssue(code=IssueCode.NOT_FOUND, details={"identifier": key})
    return VerificationResult(
        exists=False, verified=False, issues=[issue], reference={"openalex": key.partition(":")[2]}
    )


def _not_verified(result: VerificationResult) -> ReferenceNotVerified:
    return ReferenceNotVerified(
        "the work could not be verified",
        details={
            "exists": result.exists,
            "issues": [i.code.value for i in result.issues],
            "issue_details": [
                {"code": i.code.value, "blocking": i.blocking, "details": dict(i.details)}
                for i in result.issues
            ],
            "candidates": [_candidate(w) for w in result.candidates[:5]],
        },
    )


class ReferenceService:
    """Reference library operations of one workspace.

    ``literature``: the literature service to verify and look up with (its ``external_search`` mode
    governs what leaves the machine); ``None`` for the operations that never look anything up (list,
    show, confirm, remove, read). ``http_client`` / ``resolver`` / ``limiters``: injected by tests
    (full-text downloads). ``offline_reason``: set when downloads are not allowed at all (``demo``)."""

    def __init__(
        self,
        workspace: Workspace,
        literature: LiteratureService | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        resolver: Resolver | None = None,
        limiters: RateLimiterRegistry | None = None,
        app_config: AppConfig | None = None,
        offline_reason: str | None = None,
    ) -> None:
        self.ws = workspace
        self._literature = literature
        self.library = Library.for_workspace(workspace)
        self._client = http_client
        self._resolver = resolver
        self._limiters = limiters
        self._app_config = app_config
        self._offline_reason = offline_reason

    # --- helpers ------------------------------------------------------------------------------
    @property
    def literature(self) -> LiteratureService:
        if self._literature is None:
            raise RuntimeError("this operation needs a literature service")
        return self._literature

    def _writable(self) -> None:
        if self.ws.read_only:
            raise ReadOnlyWorkspace(
                "this workspace was written by a newer Orange; upgrade Orange to modify it",
                details={"path": str(self.ws.root)},
            )

    def _record(self, event_type: str, actor: Actor, subject: str | None, data: dict[str, Any]) -> None:
        with self.ws.transaction():
            self.ws.commit(NewEvent(type=event_type, actor=actor, subject=subject, data=data))

    def json(self, entry: LibraryEntry, *, csl: bool = False) -> dict[str, Any]:
        return reference_json(entry, self.ws.root, csl=csl)

    def _existing_entry(self, work: Work | None) -> LibraryEntry | None:
        """The library entry of ``work`` under any of its identifiers (``None``: not there)."""
        if work is None:
            return None
        for alias in work.aliases():
            entry = self.library.find(alias)
            if entry is not None:
                return entry
        return None

    # --- queries ------------------------------------------------------------------------------
    def list(self, status: str = "all") -> list[LibraryEntry]:
        """Entries in file order; ``status``: ``all``, ``citable``, ``unverified`` (not verified, not
        retracted) or ``retracted``."""
        if status not in STATUSES:
            raise ReferenceInputInvalid(
                f"unknown status {status!r}", details={"field": "status", "value": status}
            )
        entries = self.library.list()
        if status == "citable":
            return [e for e in entries if e.citable]
        if status == "unverified":
            return [e for e in entries if not e.verified and e.retracted is not True]
        if status == "retracted":
            return [e for e in entries if e.retracted is True]
        return entries

    def counts(self) -> dict[str, int]:
        entries = self.library.list()
        return {
            "total": len(entries),
            "citable": sum(1 for e in entries if e.citable),
            "unverified": sum(1 for e in entries if not e.verified and e.retracted is not True),
            "retracted": sum(1 for e in entries if e.retracted is True),
            "fulltext": sum(1 for e in entries if e.fulltext),
        }

    def get(self, citekey: str) -> LibraryEntry:
        return self.library.require(citekey)

    # --- add ----------------------------------------------------------------------------------
    async def add(
        self,
        *,
        text: str | None = None,
        identifier: str | None = None,
        title: str | None = None,
        authors: Sequence[str] | None = None,
        year: int | None = None,
        citekey: str | None = None,
        allow_unverified: bool = False,
        actor: Actor,
    ) -> dict[str, Any]:
        """Add a known work (``docs/dev/REFERENCES.md`` §2.1). ``text`` is an identifier or a title.
        Returns ``{entry, created, verification}``; raises :class:`ReferenceNotVerified` when the work
        cannot be verified (nothing is written) unless ``allow_unverified``."""
        self._writable()
        title = _clean(title)
        names = [n for n in (_clean(a) for a in authors or []) if n]
        if citekey is not None and not CITEKEY_RE.match(citekey):
            raise ReferenceInputInvalid(f"invalid citekey {citekey!r}", details={"field": "citekey"})
        parsed: tuple[KeyScheme, str] | None = None
        if _clean(identifier):
            parsed = parse_identifier(str(identifier))
            if parsed is None:
                raise InvalidIdentifier(f"not an identifier: {identifier!r}", details={"value": identifier})
        elif _clean(text):
            parsed = parse_identifier(str(text))
            if parsed is None and title is None:
                title = _clean(text)
        if parsed is None and not title:
            raise ReferenceInputInvalid("give an identifier or a title", details={"field": "text"})
        if parsed is not None:
            key = make_key(*parsed)
            existing = self.library.find(key)
            if existing is not None:
                return {"entry": existing, "created": False, "verification": None}

        doi = arxiv = dblp = pmid = openreview = None
        v_title, v_authors, v_year = title, list(names), year
        resolved: Work | None = None
        unsupported: LookupUnsupported | None = None
        if parsed is not None:
            scheme, value = parsed
            if scheme is KeyScheme.OPENALEX:
                try:
                    resolved = await self.literature.get(make_key(scheme, value))
                except LookupUnsupported as exc:  # OpenAlex is not among the project's sources
                    unsupported = exc
                if resolved is not None:
                    for alias in resolved.aliases():
                        existing = self.library.find(alias)
                        if existing is not None:
                            return {"entry": existing, "created": False, "verification": None}
                    doi, arxiv, dblp, pmid = (
                        resolved.ids.doi,
                        resolved.ids.arxiv,
                        resolved.ids.dblp,
                        resolved.ids.pmid,
                    )
                    v_title = title or resolved.title
                    v_authors = names or [a.display_name for a in resolved.authors]
                    v_year = year or resolved.year
            elif scheme is KeyScheme.DOI:
                doi = value
            elif scheme is KeyScheme.ARXIV:
                arxiv = value
            elif scheme is KeyScheme.DBLP:
                dblp = value
            elif scheme is KeyScheme.PMID:
                pmid = value
            elif scheme is KeyScheme.OPENREVIEW:  # checked through a title search (needs the title)
                openreview = value

        if parsed is not None and parsed[0] is KeyScheme.OPENALEX and resolved is None:
            result = _unresolved_openalex(make_key(*parsed), unsupported)
        else:
            result = await self.literature.verify_reference(
                title=v_title,
                doi=doi,
                arxiv=arxiv,
                authors=v_authors or None,
                year=v_year,
                dblp=dblp,
                pmid=pmid,
                openreview=openreview,
            )
        # The work found may be in the library already under another identifier (a title lookup, a DOI
        # whose record carries the arXiv id of a preprint entry): that entry is returned untouched — a
        # new lookup (possibly unverified) never replaces its verification.
        existing = self._existing_entry(result.work)
        if existing is not None:
            return {"entry": existing, "created": False, "verification": None}
        if not result.verified and not allow_unverified:
            raise _not_verified(result)

        before = {k.casefold() for k in self.library.citekeys()}
        if result.work is not None:
            entry = self.library.add(result.work, citekey=citekey, verification=result, keep_existing=True)
        elif parsed is not None:
            if not title:
                raise ReferenceTitleRequired(
                    "no service knows this identifier; give the work's title to keep it unverified",
                    details={"field": "title", "identifier": make_key(*parsed)},
                )
            work = Work(
                ids=WorkIds(**{parsed[0].value: parsed[1]}),
                title=title,
                authors=[Author.parse(n) for n in names],
                year=year,
            )
            entry = self.library.add(work, citekey=citekey, verification=result, keep_existing=True)
        else:
            entry, _ = self.library.add_unidentified(
                title=str(title), authors=[Author.parse(n) for n in names], year=year, citekey=citekey
            )
        created = entry.citekey.casefold() not in before
        if created:
            self._record(
                rev.REFERENCE_ADDED,
                actor,
                entry.citekey,
                {
                    "citekey": entry.citekey,
                    "key": entry.key,
                    "verified": entry.verified,
                    "method": result.method.value,
                    "origin": "identifier" if parsed is not None else ("title" if result.work else "manual"),
                },
            )
        return {"entry": entry, "created": created, "verification": _verification_json(result)}

    # --- works named by research points -------------------------------------------------------
    async def add_from_points(
        self, point_ids: Sequence[str], *, keys: Sequence[str] | None = None, actor: Actor
    ) -> dict[str, Any]:
        """Bring the works points name (closest work, refutation, score evidence, papers the user gave)
        into the library — verified ones only (``docs/dev/REFERENCES.md`` §2.2)."""
        from orange_core.points.service import PointNotFound

        self._writable()
        if not point_ids:
            raise ReferenceInputInvalid("name at least one research point", details={"field": "points"})
        if len(point_ids) > MAX_POINTS:
            raise TooManyReferences(
                f"at most {MAX_POINTS} points per request", details={"limit": MAX_POINTS, "field": "points"}
            )
        wanted: set[str] | None = None
        if keys:
            wanted = set()
            for raw in keys:
                key = canonical_key(raw) or (
                    canonical_key(make_key(*p)) if (p := parse_identifier(raw)) else None
                )
                if key is None:
                    raise InvalidIdentifier(f"not a work key: {raw!r}", details={"value": raw})
                wanted.add(key)
        named: dict[str, dict[str, Any]] = {}
        state = self.ws.state.points
        for raw in point_ids:
            pid = _normalize_point(raw)
            point = state.get(pid)
            if point is None:
                raise PointNotFound(f"research point {raw} does not exist", details={"point_id": str(raw)})
            years = point_work_years(point)
            for key, ref_title in point_work_keys(point).items():
                if wanted is not None and key not in wanted:
                    continue
                item = named.setdefault(
                    key, {"key": key, "title": ref_title, "year": years.get(key), "points": []}
                )
                if not item["title"] and ref_title:
                    item["title"] = ref_title
                if pid not in item["points"]:
                    item["points"].append(pid)
        if len(named) > MAX_POINT_KEYS:
            raise TooManyReferences(
                f"at most {MAX_POINT_KEYS} works per request",
                details={"limit": MAX_POINT_KEYS, "field": "keys"},
            )
        index: dict[str, LibraryEntry] = {}
        for entry in self.library.list():
            for alias in entry_keys(entry):
                index.setdefault(alias, entry)
        out: list[dict[str, Any]] = []
        for key, item in named.items():
            row: dict[str, Any] = {
                "key": key,
                "title": item["title"] or None,
                "points": item["points"],
                "outcome": "",
            }
            out.append(row)
            existing = index.get(key)
            if existing is not None:
                row.update(outcome="already", citekey=existing.citekey)
                continue
            try:
                result = await self._verify_key(key, item["title"] or None, item["year"])
            except LiteratureError as exc:
                row.update(outcome="error", error=exc.code)
                continue
            if result is None or not result.verified or result.work is None:
                issues = [i.code.value for i in result.issues] if result is not None else ["not_found"]
                row.update(outcome="not_verified", issues=issues)
                continue
            # the work may be in the library under another identifier (an openalex: key resolved to a
            # DOI already there): left untouched
            existing = self._existing_entry(result.work)
            if existing is not None:
                row.update(outcome="already", citekey=existing.citekey)
                for alias in entry_keys(existing):
                    index.setdefault(alias, existing)
                continue
            before = {k.casefold() for k in self.library.citekeys()}
            entry = self.library.add(result.work, verification=result, keep_existing=True)
            for alias in entry_keys(entry):
                index.setdefault(alias, entry)
            if entry.citekey.casefold() not in before:
                row.update(outcome="added", citekey=entry.citekey)
                self._record(
                    rev.REFERENCE_ADDED,
                    actor,
                    entry.citekey,
                    {
                        "citekey": entry.citekey,
                        "key": entry.key,
                        "verified": entry.verified,
                        "method": result.method.value,
                        "origin": "point",
                        "points": list(item["points"]),
                    },
                )
            else:
                row.update(outcome="already", citekey=entry.citekey)
        return {"items": out}

    async def _verify_key(self, key: str, title: str | None, year: int | None) -> VerificationResult | None:
        """Verify a canonical work key (``openalex:`` resolved first); ``None`` when OpenAlex does not
        know it. An ``openreview:`` key is checked through a title search (the title the point gives);
        an identifier none of the project's sources can look up gives ``identifier_uncheckable``."""
        scheme_text, _, value = key.partition(":")
        scheme = KeyScheme(scheme_text)
        if scheme is KeyScheme.OPENALEX:
            try:
                work = await self.literature.get(key)
            except LookupUnsupported as exc:  # OpenAlex is not among the project's sources
                return _unresolved_openalex(key, exc)
            if work is None:
                return None
            if not (work.ids.doi or work.ids.arxiv or work.ids.dblp or work.ids.pmid):
                return await self.literature.verify_reference(
                    title=title or work.title,
                    authors=[a.display_name for a in work.authors] or None,
                    year=year or work.year,
                )
            return await self.literature.verify_reference(
                title=title or work.title,
                doi=work.ids.doi,
                arxiv=work.ids.arxiv,
                dblp=work.ids.dblp,
                pmid=work.ids.pmid,
                year=year or work.year,
            )
        return await self.literature.verify_reference(
            title=title,
            doi=value if scheme is KeyScheme.DOI else None,
            arxiv=value if scheme is KeyScheme.ARXIV else None,
            dblp=value if scheme is KeyScheme.DBLP else None,
            pmid=value if scheme is KeyScheme.PMID else None,
            openreview=value if scheme is KeyScheme.OPENREVIEW else None,
            year=year,
        )

    # --- manual confirmation and removal ------------------------------------------------------
    def confirm(
        self, citekey: str, *, note: str, expected_revision: int | None = None, actor: Actor
    ) -> LibraryEntry:
        """The user confirms a work no database could verify (books, reports, a CNKI paper): recorded as
        method ``manual`` with ``note`` (what they checked). A retracted or already verified entry is
        refused."""
        self._writable()
        clean = (note or "").strip()
        if not clean or len(clean) > MAX_NOTE:
            raise ReferenceInputInvalid(
                "say what you checked (1 to 500 characters)", details={"field": "note", "max": MAX_NOTE}
            )
        entry = self.library.require(citekey)
        if entry.retracted is True:
            raise ReferenceRetracted(f"{citekey} is retracted", details={"citekey": citekey})
        if entry.verified:
            raise ReferenceAlreadyVerified(f"{citekey} is verified already", details={"citekey": citekey})
        entry = self.library.mark_verified_manually(citekey, note=clean, expected_revision=expected_revision)
        self._record(
            rev.REFERENCE_CONFIRMED, actor, citekey, {"citekey": citekey, "key": entry.key, "note": clean}
        )
        return entry

    def remove(self, citekey: str, *, expected_revision: int | None = None, actor: Actor) -> None:
        self._writable()
        entry = self.library.require(citekey)
        if not self.library.remove(citekey, expected_revision=expected_revision):
            raise LibraryEntryNotFound(f"no library entry {citekey!r}", details={"citekey": citekey})
        self._remove_fulltext_files(entry)
        self._record(rev.REFERENCE_REMOVED, actor, citekey, {"citekey": citekey, "key": entry.key})

    def _fulltext_paths(self, citekey: str) -> tuple[Path, Path, Path]:
        stem = file_stem(citekey)
        paths = self.ws.paths
        return (
            paths.references_pdf / f"{stem}.pdf",
            paths.references_parsed / f"{stem}.md",
            paths.references_parsed / f"{stem}.source",
        )

    def _remove_fulltext_files(self, entry: LibraryEntry, keep: Iterable[Path] = ()) -> None:
        """Delete the files the entry's full-text record names (inside ``references/pdf`` and
        ``references/parsed`` only), except ``keep``. Files Orange did not record are left alone."""
        kept = set(keep)
        candidates: set[Path] = set()
        for name in ("pdf", "parsed", "source_dir"):
            value = (entry.fulltext or {}).get(name)
            if isinstance(value, str) and value:
                path = self.ws.root / value
                if self._inside_references(path):
                    candidates.add(path)
        for path in candidates - kept:
            remove_path(path)

    def _inside_references(self, path: Path) -> bool:
        parents = (self.ws.paths.references_pdf, self.ws.paths.references_parsed)
        return any(path.parent == p or p in path.parents for p in parents) and ".." not in path.parts

    # --- retractions --------------------------------------------------------------------------
    async def recheck_retractions(
        self,
        citekeys: Sequence[str] | None = None,
        *,
        older_than: timedelta | None = RECHECK_AFTER,
        actor: Actor,
    ) -> RetractionReport:
        """Ask again whether the works are retracted (only their DOIs and PubMed ids are sent;
        :meth:`LiteratureService.recheck_retraction`). ``citekeys``: these
        entries (``None``: the whole library); ``older_than``: skip entries checked more recently
        (``None`` forces, and then no cached service answer is used either — except offline, where
        only the cache answers; otherwise cached answers at most a day old are used). The answers
        are stored in the library (:meth:`Library.set_retraction`) with the time they were given as
        ``checked_at``."""
        self._writable()
        report = RetractionReport(offline=self.literature.settings.external_search == "off")
        if citekeys is None:
            entries = self.library.list()
        else:
            entries = []
            seen: set[str] = set()
            for key in citekeys:
                if key in seen:
                    continue
                seen.add(key)
                entry = self.library.get(key)
                if entry is None:
                    report.missing.append(key)
                else:
                    entries.append(entry)
        now = utcnow()
        max_age = timedelta(0) if older_than is None else RETRACTION_MAX_AGE
        for entry in entries:
            doi, pmid = entry_doi(entry), entry_pmid(entry)
            if doi is None and pmid is None:
                report.no_doi.append(entry.citekey)
                continue
            checked = retraction_checked_at(entry)
            if older_than is not None and checked is not None and now - checked < older_than:
                report.skipped_fresh.append(entry.citekey)
                continue
            report.checked.append(entry.citekey)
            try:
                status, issues = await self.literature.recheck_retraction(
                    doi, max_age=max_age, pmid=pmid, retracted=entry.retracted
                )
            except LiteratureError as exc:
                report.errors.append({"citekey": entry.citekey, "code": exc.code})
                continue
            was_retracted = entry.retracted is True
            answered = utcnow()
            if status.fetched_at is not None:
                answered = min(answered, status.fetched_at)
            entry = self.library.set_retraction(entry.citekey, status, issues, checked_at=answered)
            if retraction_check_failed(status, issues):
                report.errors.append({"citekey": entry.citekey, "code": status.error or "no_source"})
                continue
            if status.retracted is not None:
                self._mark_fulltext(entry, retracted=status.retracted)
            if status.retracted is True:
                report.retracted.append(entry.citekey)
                if not was_retracted:
                    report.newly_retracted.append(entry.citekey)
            elif status.retracted is False:
                if was_retracted:
                    report.unretracted.append(entry.citekey)
            else:
                report.unknown.append(entry.citekey)
            if status.concerns:
                report.concerns.append(entry.citekey)
        if report.checked:
            self._record(rev.REFERENCE_RETRACTIONS_CHECKED, actor, None, report.event_data())
        return report

    def _mark_fulltext(self, entry: LibraryEntry, *, retracted: bool) -> None:
        """Make the RETRACTED marks of the entry's parsed full text (if any) match a definitive
        retraction answer (:func:`~orange_core.references.fulltext.mark_retracted`). A file that cannot
        be rewritten (gone, a link, unreadable) is logged and left alone."""
        rel = (entry.fulltext or {}).get("parsed")
        if not isinstance(rel, str) or not rel:
            return
        path = self.ws.root / rel
        if not self._inside_references(path):
            return
        retraction = entry.retraction or {}
        try:
            mark_retracted(
                path,
                retracted,
                notice=retraction.get("notice") or None,
                checked_at=str(retraction.get("checked_at") or ""),
            )
        except (OSError, ValueError, ReferencesError, yaml.YAMLError) as exc:
            log.warning(
                "could not mark the full text of %s (retracted=%s): %r", entry.citekey, retracted, exc
            )

    # --- full text ----------------------------------------------------------------------------
    def _check_downloads_allowed(self) -> None:
        if self._offline_reason:
            raise ReferencesOffline(
                "downloads are off in this mode", details={"reason": self._offline_reason}
            )
        if self.literature.settings.external_search == "off":
            raise ReferencesOffline(
                "the project's literature access is off (literature.external_search = off)",
                details={"reason": "external_search_off"},
            )

    @contextlib.asynccontextmanager
    async def _http(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._client is not None:
            yield self._client
            return
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0), trust_env=False) as client:
            yield client

    def _staging(self) -> Path:
        folder = self.ws.paths.cache_dir / "downloads" / "references"
        folder.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="fetch-", dir=folder))

    async def fetch_fulltext(
        self, citekey: str, *, prefer: str = "auto", refresh: bool = False, actor: Actor
    ) -> dict[str, Any]:
        """Download the open-access full text of an entry and parse it (``docs/dev/REFERENCES.md`` §4):
        ``auto`` tries the arXiv LaTeX source, then the arXiv PDF, then the open-access PDF the literature
        services know; ``source`` / ``pdf`` force one kind. Returns ``{entry, fulltext}``. A retracted
        work is refused (:class:`FulltextRetracted`)."""
        self._writable()
        if prefer not in ("auto", "source", "pdf"):
            raise ReferenceInputInvalid(f"unknown preference {prefer!r}", details={"field": "prefer"})
        self._check_downloads_allowed()
        entry = self.library.require(citekey)
        if entry.retracted is True:
            raise FulltextRetracted(
                f"{citekey} is retracted; its full text is not fetched", details={"citekey": citekey}
            )
        _, parsed_path, _ = self._fulltext_paths(citekey)
        if (
            entry.fulltext
            and not refresh
            and (self.ws.root / str(entry.fulltext.get("parsed") or "")).is_file()
        ):
            raise FulltextExists(f"{citekey} has full text already", details={"citekey": citekey})
        if parsed_path.is_symlink():
            raise FulltextFileLink("the parsed file is a link", details={"file": parsed_path.name})
        ids = _entry_ids(entry)
        arxiv = normalize_arxiv_id(ids.get("arxiv")) if ids.get("arxiv") else None
        candidates: list[tuple[str, str | None]] = []
        if arxiv and prefer in ("auto", "source"):
            candidates.append((ORIGIN_ARXIV_SOURCE, f"https://arxiv.org/e-print/{arxiv}"))
        if arxiv and prefer in ("auto", "pdf"):
            candidates.append((ORIGIN_ARXIV_PDF, f"https://arxiv.org/pdf/{arxiv}"))
        if prefer in ("auto", "pdf"):
            candidates.append((ORIGIN_OA_PDF, None))  # resolved when reached
        if not candidates:
            raise NoOpenAccess(
                f"{citekey} has no arXiv source", details={"citekey": citekey, "reason": "no_arxiv"}
            )
        attempts: list[dict[str, Any]] = []
        last_error: ReferencesError | None = None
        info: dict[str, Any] | None = None
        async with self._http() as client:
            for origin, url in candidates:
                if origin == ORIGIN_OA_PDF:
                    url = await self._oa_pdf_url(entry)
                    if url is None or any(a.get("url") == url for a in attempts):
                        continue
                assert url is not None
                try:
                    if origin == ORIGIN_ARXIV_SOURCE:
                        info = await self._fetch_source(client, entry, url)
                    else:
                        info = await self._fetch_pdf(client, entry, url, origin)
                except ReferencesError as exc:
                    attempts.append({"origin": origin, "url": url, "code": exc.code})
                    last_error = exc
                    continue
                if info is not None:
                    break
        if info is None:
            if last_error is not None:
                last_error.details = {**(last_error.details or {}), "attempts": attempts}
                raise last_error
            raise NoOpenAccess(
                f"no open-access full text is known for {citekey}",
                details={"citekey": citekey, "reason": "none"},
            )
        info["attempts"] = attempts
        old = entry
        entry = self.library.set_fulltext(citekey, info)
        keep = [
            self.ws.root / v for k in ("pdf", "parsed", "source_dir") if isinstance(v := info.get(k), str)
        ]
        self._remove_fulltext_files(old, keep=keep)
        self._record(
            rev.REFERENCE_FULLTEXT_FETCHED,
            actor,
            citekey,
            {
                "citekey": citekey,
                "key": entry.key,
                "origin": info["origin"],
                "chars": info.get("chars"),
                "pages": info.get("pages"),
                "hidden_removed": dict(info.get("hidden_removed") or {}),
            },
        )
        return {"entry": entry, "fulltext": info}

    async def _oa_pdf_url(self, entry: LibraryEntry) -> str | None:
        if entry.oa_pdf_url:
            return entry.oa_pdf_url
        if not entry.key:
            return None
        try:
            work = await self.literature.get(entry.key, enrich=True)
        except LiteratureError as exc:
            log.info("open-access lookup of %s failed: %s", entry.citekey, exc.code)
            return None
        url = work.oa_pdf_url if work is not None else None
        if url:
            self.library.set_oa_pdf_url(entry.citekey, url)
        return url

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.ws.root).as_posix()

    async def _download(self, client: httpx.AsyncClient, url: str, dest: Path, limit: int) -> Any:
        return await download(
            client, url, dest, limit=limit, resolver=self._resolver, limiters=self._limiters
        )

    async def _fetch_source(
        self, client: httpx.AsyncClient, entry: LibraryEntry, url: str
    ) -> dict[str, Any] | None:
        _, parsed_path, source_dir = self._fulltext_paths(entry.citekey)
        staging = self._staging()
        try:
            archive = staging / "eprint"
            got = await self._download(client, url, archive, MAX_EPRINT_BYTES)
            unpacked = staging / "source"
            eprint = await asyncio.to_thread(unpack_eprint, archive, unpacked)
            if eprint.kind == "pdf" and eprint.pdf is not None:
                return await self._use_pdf(entry, eprint.pdf, got, ORIGIN_ARXIV_PDF)
            if eprint.kind not in ("tar", "tex") or not eprint.files:
                raise FulltextUnreadable("the e-print has no LaTeX source", details={"reason": "no_source"})
            doc = await asyncio.to_thread(latex_to_markdown, unpacked)
            if len(doc.markdown) < MIN_SOURCE_CHARS:
                raise FulltextUnreadable(
                    "the LaTeX source gives too little text", details={"reason": "too_short"}
                )
            fetched_at = format_ts(utcnow())
            text = parsed_document(
                {
                    "title": entry.title or doc.title,
                    "citekey": entry.citekey,
                    "key": entry.key,
                    "origin": ORIGIN_ARXIV_SOURCE,
                    "source_url": got.url,
                    "fetched_at": fetched_at,
                },
                doc.markdown
                if doc.markdown.lstrip().startswith("# ")
                else f"# {entry.title}\n\n{doc.markdown}",
            )
            if source_dir.is_symlink():
                raise FulltextFileLink("the source folder is a link", details={"file": source_dir.name})
            source_dir.parent.mkdir(parents=True, exist_ok=True)
            remove_path(source_dir)
            shutil.move(str(unpacked), str(source_dir))
            atomic_write_text(parsed_path, text)
            return {
                "origin": ORIGIN_ARXIV_SOURCE,
                "parsed": self._rel(parsed_path),
                "pdf": None,
                "source_dir": self._rel(source_dir),
                "url": got.url,
                "sha256": got.sha256,
                "bytes": got.bytes,
                "pages": None,
                "chars": len(doc.markdown),
                "hidden_removed": doc.hidden_removed,
                "reader": "latex-1",
                "main_file": doc.main_file,
                "fetched_at": fetched_at,
            }
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    async def _fetch_pdf(
        self, client: httpx.AsyncClient, entry: LibraryEntry, url: str, origin: str
    ) -> dict[str, Any] | None:
        staging = self._staging()
        try:
            tmp = staging / "download.pdf"
            got = await self._download(client, url, tmp, MAX_PDF_BYTES)
            return await self._use_pdf(entry, tmp, got, origin)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    async def _use_pdf(self, entry: LibraryEntry, tmp: Path, got: Any, origin: str) -> dict[str, Any]:
        """Check, parse and store a downloaded PDF (``tmp`` is moved into ``references/pdf/``)."""
        from orange_core.kb.errors import KbIngestError
        from orange_core.kb.ingest import read_pdf_best

        head = await asyncio.to_thread(_head, tmp)
        if head.lstrip()[:5] != b"%PDF-":
            raise FulltextNotPdf(
                "the open-access link did not give a PDF",
                details={"url": got.url, "content_type": got.content_type},
            )
        try:
            pdf = await asyncio.to_thread(read_pdf_best, tmp, self._app_config)
        except KbIngestError as exc:
            reason = (exc.details or {}).get("reason", "invalid_pdf")
            raise FulltextUnreadable(
                f"the PDF could not be read ({reason})", details={"reason": reason}
            ) from exc
        body = "\n\n".join(p.strip() for p in pdf.pages if p.strip())
        if not body.strip():
            raise FulltextUnreadable("the PDF has no text layer", details={"reason": "no_text"})
        pdf_path, parsed_path, _ = self._fulltext_paths(entry.citekey)
        fetched_at = format_ts(utcnow())
        text = parsed_document(
            {
                "title": entry.title or pdf.title,
                "citekey": entry.citekey,
                "key": entry.key,
                "origin": origin,
                "source_url": got.url,
                "fetched_at": fetched_at,
            },
            f"# {entry.title or pdf.title or entry.citekey}\n\n{body}",
        )
        await asyncio.to_thread(move_into_place, tmp, pdf_path)
        atomic_write_text(parsed_path, text)
        hidden = dict(pdf.hidden.pieces) if pdf.hidden is not None else {}
        return {
            "origin": origin,
            "parsed": self._rel(parsed_path),
            "pdf": self._rel(pdf_path),
            "source_dir": None,
            "url": got.url,
            "sha256": got.sha256,
            "bytes": got.bytes,
            "pages": len(pdf.pages),
            "chars": len(body),
            "hidden_removed": hidden,
            "reader": pdf.reader,
            "fetched_at": fetched_at,
        }

    def read_fulltext(self, citekey: str, *, limit: int = MAX_FULLTEXT_READ) -> dict[str, Any]:
        """The parsed full text of an entry (at most ``limit`` bytes of UTF-8; ``truncated`` says so)."""
        entry = self.library.require(citekey)
        rel = (entry.fulltext or {}).get("parsed")
        if not isinstance(rel, str) or not rel:
            raise FulltextNotFound(f"{citekey} has no full text", details={"citekey": citekey})
        base = self.ws.paths.references_parsed
        path = self.ws.root / rel
        if ".." in path.parts:
            raise FulltextNotFound(f"{citekey} has no full text", details={"citekey": citekey})
        try:
            sub = path.relative_to(base)
        except ValueError as exc:
            raise FulltextNotFound(f"{citekey} has no full text", details={"citekey": citekey}) from exc
        if not sub.parts:
            raise FulltextNotFound(f"{citekey} has no full text", details={"citekey": citekey})
        cur = base
        for part in sub.parts:
            cur = cur / part
            if cur.is_symlink():
                raise FulltextFileLink("the parsed file is a link", details={"file": sub.as_posix()})
        try:
            if not path.resolve().is_relative_to(base.resolve()):
                raise FulltextFileLink("the parsed file is a link", details={"file": sub.as_posix()})
        except (OSError, RuntimeError) as exc:
            raise FulltextFileLink("the parsed file is a link", details={"file": sub.as_posix()}) from exc
        try:
            with open(path, "rb") as fh:
                data = fh.read(limit + 1)
        except FileNotFoundError as exc:
            raise FulltextNotFound(f"{citekey} has no full text", details={"citekey": citekey}) from exc
        truncated = len(data) > limit
        text = data[:limit].decode("utf-8", errors="ignore")
        return {
            "citekey": citekey,
            "path": rel,
            "text": text,
            "truncated": truncated,
            "origin": (entry.fulltext or {}).get("origin"),
        }


def _head(path: Path, size: int = 1024 + 5) -> bytes:
    """The first bytes of a file (a PDF may start with up to 1 KiB of whitespace before ``%PDF-``)."""
    with open(path, "rb") as fh:
        return fh.read(size)


def _entry_ids(entry: LibraryEntry) -> dict[str, Any]:
    custom = entry.csl.get("custom")
    meta = custom.get("orange") if isinstance(custom, dict) else None
    ids = meta.get("ids") if isinstance(meta, dict) else None
    return dict(ids) if isinstance(ids, dict) else {}
