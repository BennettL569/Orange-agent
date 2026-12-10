"""Reference papers given with a research point (plan §5.2.1 "参考论文（DOI、arXiv 或 PDF）").

A user who adds a point may name papers (a DOI, an arXiv id, another work key or a title) and attach PDFs.
Before, these reached the card completion only as a comma-joined string. Here they are:

* **resolved** through :class:`~orange_core.literature.LiteratureService` — identifiers with
  :meth:`~orange_core.literature.LiteratureService.verify_reference` (retraction check included), other text
  as a title lookup (outside ``external_search = "full"`` the service sends only the title's keywords; the
  identifiers themselves are public). A resolved work becomes a verified
  :class:`~orange_core.shared_types.WorkRef`: the card's first closest works, and a fixed member of the
  verification's candidate pool (``explore.pipelines``);
* **read** when they are PDFs: the stored copy (``references/pdf/``, git-ignored and never exported) goes
  through the knowledge base's visible-text reader (:func:`~orange_core.kb.ingest.read_pdf_best`), which leaves
  out text a reader cannot see (white, tiny, clipped, off-page …). A DOI or arXiv id in the *visible* text of
  the first pages identifies the paper (checked against the PDF's visible title when it has one), else its
  visible title is looked up.

Only metadata goes into the event log (:class:`~orange_core.points.model.ReferenceResolution`: status, the
work, the PDF's title, page count and whether hidden text was removed). Abstracts and the PDF text excerpts
are prompt data only (:class:`ResolvedReferences`); they live in step results, never in events or git.

Also here: storing an uploaded PDF or an import source (:func:`store_reference_pdf`, :func:`store_import_source`)
and reading it back with its hash checked (:func:`stored_file`).

A job that meets the same stored PDF several times — an import attaches its source PDF to every idea it
creates — passes a :class:`PdfCache`: the PDF is then parsed once and identified once per job, not once per
point.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from orange_core.errors import OrangeError, ValidationFailed
from orange_core.kb.errors import KbIngestError
from orange_core.kb.ingest import PdfText, read_pdf_best, usable_pdf_title
from orange_core.literature.errors import LookupUnsupported
from orange_core.literature.identifiers import (
    KeyScheme,
    make_key,
    normalize_arxiv_id,
    normalize_doi,
    parse_identifier,
)
from orange_core.points.model import ReferencePdf, ReferenceResolution, UserInputs
from orange_core.shared_types import WorkRef

__all__ = [
    "IMPORT_DIR",
    "MAX_NOTES_BYTES",
    "MAX_PATH_PDF_BYTES",
    "MAX_PDFS",
    "MAX_PDF_EXCERPT",
    "MAX_UPLOAD_PDF_BYTES",
    "REFERENCE_PDF_DIR",
    "ImportRejected",
    "PdfCache",
    "PdfRejected",
    "ResolvedReferences",
    "SourceMissing",
    "closest_from_references",
    "identifiers_in_text",
    "merge_references",
    "pending_references",
    "read_reference_pdf",
    "reference_context",
    "references_prompt_text",
    "resolve_references",
    "safe_file_name",
    "store_import_source",
    "store_reference_pdf",
    "stored_file",
]

log = logging.getLogger(__name__)

#: Workspace folder of supplied PDFs (git-ignored, left out of exports: plan §5.1).
REFERENCE_PDF_DIR = "references/pdf"
#: Folder of import sources (notes) inside the workspace's cache folder.
IMPORT_DIR = "imports"
#: PDFs per point.
MAX_PDFS = 5
#: Size limits: an uploaded PDF (base64 in a JSON body of at most 16 MiB), a PDF read from a local path,
#: a notes file.
MAX_UPLOAD_PDF_BYTES = 10 * 1024 * 1024
MAX_PATH_PDF_BYTES = 50 * 1024 * 1024
MAX_NOTES_BYTES = 2 * 1024 * 1024
#: Characters of a PDF's visible text given to the card completion, and of an abstract.
MAX_PDF_EXCERPT = 8000
MAX_ABSTRACT = 1500
#: Visible pages searched for the PDF's own DOI / arXiv id.
_ID_PAGES = 2


class PdfRejected(ValidationFailed):
    """A supplied PDF was refused (``details.reason``: ``not_pdf``, ``too_large``, ``too_many``, ``empty``,
    ``invalid_base64``, ``not_a_file``)."""

    code = "points.pdf_rejected"


class ImportRejected(ValidationFailed):
    """A notes file or PDF to import was refused (``details.reason``: ``unsupported_type``, ``too_large``,
    ``empty``, ``not_utf8``, ``unreadable``, ``invalid_base64``, ``no_source``, ``two_sources``)."""

    code = "points.import_rejected"


class SourceMissing(OrangeError):
    """A stored reference PDF or import source is gone or was changed since it was stored."""

    code = "points.import_source_missing"
    http_status = 409


class ResolvedReferences(BaseModel):
    """Result of :func:`resolve_references` / :func:`reference_context`. ``references`` go into the point;
    ``pdf_texts`` (stored path → visible-text excerpt) and ``abstracts`` (work key → abstract) are only for
    prompts."""

    references: list[ReferenceResolution] = Field(default_factory=list)
    pdf_texts: dict[str, str] = Field(default_factory=dict)
    abstracts: dict[str, str] = Field(default_factory=dict)


@dataclass
class PdfCache:
    """What one job learnt about stored reference PDFs, keyed by ``(path, sha256)``: their visible text
    (parsed once) and their resolution (identified once; a failed lookup — status ``error`` — is not kept,
    so the next point tries again). Job steps get their arguments unserialized, so a job keeps one in
    memory; a resumed job starts with an empty one."""

    texts: dict[tuple[str, str], PdfText] = field(default_factory=dict)
    resolutions: dict[tuple[str, str], ReferenceResolution] = field(default_factory=dict)


# --- storing and reading files ----------------------------------------------------------------


def safe_file_name(name: str, *, default: str = "file", max_len: int = 60) -> str:
    """ASCII file stem for a stored copy: other characters become ``-``; never empty, never hidden."""
    stem = Path(name.replace("\\", "/")).name.lstrip(".")
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", stem).strip("-_")[:max_len].strip("-_")
    return cleaned or default


def _write_once(folder: Path, file_name: str, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / file_name
    if target.is_symlink():
        raise PdfRejected(f"{file_name}: a link is in the way", details={"reason": "not_a_file"})
    if target.exists():
        if target.is_file() and target.read_bytes() == data:
            return target
        raise PdfRejected(f"{file_name}: another file has this name", details={"reason": "not_a_file"})
    tmp = folder / f".{file_name}.tmp"
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


def store_reference_pdf(
    root: Path, name: str, data: bytes, *, max_bytes: int = MAX_UPLOAD_PDF_BYTES
) -> ReferencePdf:
    """Store a supplied PDF as ``references/pdf/<sha256[:12]>-<name>.pdf`` (the same content gives the same
    file; a different file is never overwritten) and describe it. Raises :class:`PdfRejected`."""
    if not data:
        raise PdfRejected(f"{name}: the file is empty", details={"reason": "empty", "name": name})
    if len(data) > max_bytes:
        raise PdfRejected(
            f"{name}: larger than {max_bytes} bytes",
            details={"reason": "too_large", "name": name, "max": max_bytes},
        )
    if not data.lstrip()[:5] == b"%PDF-":
        raise PdfRejected(f"{name}: not a PDF file", details={"reason": "not_pdf", "name": name})
    digest = hashlib.sha256(data).hexdigest()
    file_name = f"{digest[:12]}-{safe_file_name(name, default='paper')}.pdf"
    _write_once(root / REFERENCE_PDF_DIR, file_name, data)
    return ReferencePdf(
        name=Path(name.replace("\\", "/")).name[:255] or file_name,
        path=f"{REFERENCE_PDF_DIR}/{file_name}",
        sha256=digest,
        size=len(data),
    )


def store_import_source(cache_dir: Path, name: str, data: bytes, suffix: str) -> tuple[str, str]:
    """Store a notes file to import under ``<cache>/imports/<sha256[:12]>-<name><suffix>``; returns
    ``(path relative to the cache folder, sha256)``."""
    digest = hashlib.sha256(data).hexdigest()
    file_name = f"{digest[:12]}-{safe_file_name(name, default='notes')}{suffix}"
    _write_once(cache_dir / IMPORT_DIR, file_name, data)
    return f"{IMPORT_DIR}/{file_name}", digest


def stored_file(base: Path, relative: str, digest: str) -> Path:
    """The stored file ``base / relative`` if it is still the one stored (a regular file directly in its
    folder, not a link, same SHA-256); raises :class:`SourceMissing` otherwise."""
    rel = Path(relative)
    path = base / rel
    if (
        rel.is_absolute()
        or ".." in rel.parts
        or len(rel.parts) < 2
        or path.is_symlink()
        or not path.is_file()
        or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    ):
        raise SourceMissing(
            f"{relative} is missing or was changed",
            details={"path": relative, "reason": "missing_or_changed"},
        )
    return path


def read_reference_pdf(
    root: Path, pdf: ReferencePdf, app_config: Any = None, cache: PdfCache | None = None
) -> PdfText:
    """The visible text of a stored reference PDF (:func:`~orange_core.kb.ingest.read_pdf_best`); with
    ``cache``, a PDF this job read before is not parsed again (its hash is still checked)."""
    if not pdf.path.startswith(f"{REFERENCE_PDF_DIR}/"):
        raise SourceMissing(f"{pdf.path} is not a stored reference PDF", details={"path": pdf.path})
    path = stored_file(root, pdf.path, pdf.sha256)
    key = (pdf.path, pdf.sha256)
    if cache is not None and key in cache.texts:
        return cache.texts[key]
    text = read_pdf_best(path, app_config)
    if cache is not None:
        cache.texts[key] = text
    return text


# --- what is still to resolve -------------------------------------------------------------------


def _identity(ref: ReferenceResolution) -> str:
    return f"pdf:{ref.pdf_path}" if ref.kind == "pdf" else f"in:{ref.input}"


def _settled(ref: ReferenceResolution) -> bool:
    """A resolution that is not looked up again: everything but a failed lookup (``error``) and an
    identifier none of the project's sources could look up (``identifier_uncheckable`` — a PubMed id
    without Europe PMC, an OpenAlex id without OpenAlex: the source may have been enabled since; asking
    again costs nothing while it is not). A DOI of another registration agency (``unverifiable_registry``)
    stays as it is."""
    if ref.status == "error":
        return False
    return not (ref.status == "unverifiable" and "identifier_uncheckable" in ref.issues)


def pending_references(user: UserInputs) -> tuple[list[str], list[ReferencePdf]]:
    """The papers and PDFs of ``user`` without a resolution yet, or whose last lookup failed (``error``)
    or could not be made with the project's sources (:func:`_settled`): tried again."""
    done = {_identity(r) for r in user.references if _settled(r)}
    papers = [p for p in dict.fromkeys(user.papers) if f"in:{p}" not in done]
    pdfs = [p for p in {p.path: p for p in user.pdfs}.values() if f"pdf:{p.path}" not in done]
    return papers, pdfs


def merge_references(
    old: Sequence[ReferenceResolution], new: Sequence[ReferenceResolution]
) -> list[ReferenceResolution]:
    """``old`` with the entries of ``new`` replacing those of the same input / PDF (order kept)."""
    merged = {_identity(r): r for r in old}
    for ref in new:
        merged[_identity(ref)] = ref
    return list(merged.values())


def closest_from_references(refs: Iterable[ReferenceResolution]) -> list[WorkRef]:
    """The verified works of ``refs`` (status ``resolved``), deduplicated by key."""
    out: dict[str, WorkRef] = {}
    for ref in refs:
        if ref.status == "resolved" and ref.work is not None and ref.work.verified:
            out.setdefault(ref.work.key, ref.work)
    return list(out.values())


# --- resolving ----------------------------------------------------------------------------------

_DOI_IN_TEXT = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>()\[\]{}]+", re.IGNORECASE)
_ARXIV_IN_TEXT = re.compile(
    r"(?:\barxiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)


def identifiers_in_text(text: str) -> list[str]:
    """Work keys (``doi:`` / ``arxiv:``) written in ``text``, in order of appearance. An arXiv id counts only
    with its ``arXiv:`` label or an arxiv.org link (a bare ``2401.01234`` may be anything)."""
    found: list[tuple[int, str]] = []
    for m in _DOI_IN_TEXT.finditer(text):
        doi = normalize_doi(m.group(0).rstrip(".,;:"))
        if doi:
            parsed = parse_identifier(doi)
            if parsed is not None:
                found.append((m.start(), make_key(*parsed)))
    for m in _ARXIV_IN_TEXT.finditer(text):
        arx = normalize_arxiv_id(m.group(1))
        if arx:
            found.append((m.start(), make_key(KeyScheme.ARXIV, arx)))
    return list(dict.fromkeys(key for _, key in sorted(found)))


_ERROR_ISSUES = frozenset({"source_error", "offline"})
_NOT_BLOCKING_FOR_EXISTENCE = frozenset({"retraction_unchecked", "expression_of_concern"})
#: The identifier is real or may be, but nothing Orange can ask checks it: a DOI of another registration
#: agency, or an identifier none of the project's sources looks up (a PubMed id without Europe PMC, an
#: OpenReview id without a title, OpenReview not among the sources).
_UNCHECKABLE_ISSUES = frozenset({"unverifiable_registry", "identifier_uncheckable"})


def _transient(issue: Any) -> bool:
    """A blocking issue that says a service could not be asked (try again later), not that the work is
    wrong: a failed or offline source, a DOI whose registry could not be reached (``doi_unconfirmed``
    with reason ``error``)."""
    code = issue.code.value
    if code in _ERROR_ISSUES:
        return True
    return code == "doi_unconfirmed" and (issue.details or {}).get("reason") == "error"


def _status_of(result: Any) -> str:
    codes = {i.code.value for i in result.issues}
    if result.verified:
        return "resolved"
    if result.exists and result.work is not None:
        if "retracted" in codes:
            return "retracted"
        blocking = [i for i in result.issues if i.blocking and i.code.value not in _NOT_BLOCKING_FOR_EXISTENCE]
        if not blocking:
            return "resolved"  # the work exists; whether it may be cited is the citation gate's question
        if all(_transient(i) for i in blocking):
            return "error"  # a registry could not be asked: looked up again later
        return "not_found"  # found something else (title mismatch, identifier conflict, a wrong DOI)
    if codes & _ERROR_ISSUES:
        return "error"
    if codes & _UNCHECKABLE_ISSUES:
        return "unverifiable"
    if codes & {"invalid_identifier", "insufficient_input"}:
        return "invalid"
    return "not_found"


def _work_ref(work: Any, *, verified: bool) -> WorkRef:
    return WorkRef(
        key=work.key,
        title=work.title or work.key,
        year=work.year,
        venue=work.venue,
        url=work.url,
        verified=verified,
    )


async def _verify(
    literature: Any, out: ResolvedReferences, **claim: Any
) -> tuple[str, WorkRef | None, list[str]]:
    """One ``verify_reference`` call → ``(status, work, issue codes)``; never raises."""
    try:
        result = await literature.verify_reference(**claim)
    except OrangeError as exc:
        return "error", None, [exc.code]
    except Exception as exc:  # one bad reference never fails the point
        log.warning("reference lookup failed: %s", type(exc).__name__)
        return "error", None, ["source_error"]
    status = _status_of(result)
    issues = list(dict.fromkeys(i.code.value for i in result.issues))
    work = None
    if result.work is not None and status in ("resolved", "retracted"):
        work = _work_ref(result.work, verified=status == "resolved")
        if result.work.abstract:
            out.abstracts[result.work.key] = result.work.abstract[:MAX_ABSTRACT]
    return status, work, issues


async def _lookup_key(
    literature: Any, key: str, out: ResolvedReferences
) -> tuple[str, WorkRef | None, list[str]]:
    """An OpenAlex id (``verify_reference`` takes none): OpenAlex's record is looked up, then verified like
    any other reference through the identifiers it lists — the DOI cross-check and the retraction check
    included, as ``orange ref add`` does — or through its title when it lists none. Without OpenAlex
    among the project's sources the id cannot be checked (``identifier_uncheckable``, as in the reference
    library), which is not a failed lookup to try again."""
    try:
        work = await literature.get(key)
    except LookupUnsupported:
        return "unverifiable", None, ["identifier_uncheckable"]
    except OrangeError as exc:
        return ("invalid" if exc.code.endswith("invalid_identifier") else "error"), None, [exc.code]
    except Exception as exc:
        log.warning("reference lookup failed: %s", type(exc).__name__)
        return "error", None, ["source_error"]
    if work is None:
        return "not_found", None, ["not_found"]
    ids = work.ids
    if ids.doi or ids.arxiv or ids.dblp or ids.pmid:
        claim: dict[str, Any] = {
            "title": work.title or None,
            "doi": ids.doi,
            "arxiv": ids.arxiv,
            "dblp": ids.dblp,
            "pmid": ids.pmid,
            "year": work.year,
        }
    else:
        claim = {
            "title": work.title or None,
            "authors": [a.display_name for a in work.authors] or None,
            "year": work.year,
        }
    return await _verify(literature, out, **claim)


async def _resolve_text(literature: Any, value: str, out: ResolvedReferences) -> ReferenceResolution:
    parsed = parse_identifier(value)
    if parsed is None:
        status, work, issues = await _verify(literature, out, title=value)
        return ReferenceResolution(input=value, kind="title", status=status, work=work, issues=issues)  # type: ignore[arg-type]
    scheme, ident = parsed
    kind = scheme.value
    if scheme is KeyScheme.OPENALEX:
        status, work, issues = await _lookup_key(literature, make_key(scheme, ident), out)
    else:
        status, work, issues = await _verify(literature, out, **{kind: ident})
    return ReferenceResolution(input=value, kind=kind, status=status, work=work, issues=issues)  # type: ignore[arg-type]


async def _resolve_pdf(
    literature: Any,
    root: Path,
    pdf: ReferencePdf,
    out: ResolvedReferences,
    app_config: Any,
    cache: PdfCache | None = None,
) -> ReferenceResolution:
    key = (pdf.path, pdf.sha256)
    if cache is not None and key in cache.resolutions:
        if (known := cache.texts.get(key)) is not None:
            out.pdf_texts[pdf.path] = "\n\n".join(known.pages)[:MAX_PDF_EXCERPT]
        return cache.resolutions[key].model_copy(update={"input": pdf.name}, deep=True)
    resolution = await _read_and_identify_pdf(literature, root, pdf, out, app_config, cache)
    if cache is not None and resolution.status != "error":
        cache.resolutions[key] = resolution
    return resolution


async def _read_and_identify_pdf(
    literature: Any,
    root: Path,
    pdf: ReferencePdf,
    out: ResolvedReferences,
    app_config: Any,
    cache: PdfCache | None,
) -> ReferenceResolution:
    try:
        text = await asyncio.to_thread(read_reference_pdf, root, pdf, app_config, cache)
    except KbIngestError as exc:
        reason = str((exc.details or {}).get("reason") or exc.code)
        return ReferenceResolution(
            input=pdf.name, kind="pdf", status="unreadable", pdf_path=pdf.path, issues=[reason]
        )
    except SourceMissing:
        return ReferenceResolution(
            input=pdf.name, kind="pdf", status="unreadable", pdf_path=pdf.path, issues=["missing_or_changed"]
        )
    except OSError:
        return ReferenceResolution(
            input=pdf.name, kind="pdf", status="unreadable", pdf_path=pdf.path, issues=["io_error"]
        )
    pages = list(text.pages)
    visible = "\n\n".join(pages)
    out.pdf_texts[pdf.path] = visible[:MAX_PDF_EXCERPT]
    title = text.title if usable_pdf_title(text.title) else ""
    status, work, issues = "read", None, []
    keys = identifiers_in_text("\n".join(pages[:_ID_PAGES]))
    if keys:
        scheme, ident = parse_identifier(keys[0]) or (None, "")
        claim: dict[str, Any] = {str(getattr(scheme, "value", "doi")): ident}
        if title:
            claim["title"] = title  # a DOI of a cited paper on page 2 must not stand for this one
        status, work, issues = await _verify(literature, out, **claim)
    if status != "resolved" and title:
        status, work, issues = await _verify(literature, out, title=title)
    if status in ("not_found", "invalid"):
        status = "read"  # the PDF was read; only its paper could not be identified
    return ReferenceResolution(
        input=pdf.name,
        kind="pdf",
        status=status,  # type: ignore[arg-type]
        work=work,
        pdf_path=pdf.path,
        pdf_title=title or None,
        pages=len(pages),
        hidden_text_removed=text.hidden is not None,
        issues=issues,
    )


async def resolve_references(
    literature: Any,
    root: Path,
    papers: Sequence[str],
    pdfs: Sequence[ReferencePdf],
    *,
    app_config: Any = None,
    pdf_cache: PdfCache | None = None,
) -> ResolvedReferences:
    """Resolve ``papers`` (identifiers or titles) and read and identify ``pdfs`` (stored under ``root``).
    One failing reference never fails the others: it gets status ``error`` / ``unreadable``. ``pdf_cache``:
    the job's :class:`PdfCache` (a PDF it parsed / identified before is not parsed / looked up again)."""
    out = ResolvedReferences()
    for value in papers:
        out.references.append(await _resolve_text(literature, value, out))
    for pdf in pdfs:
        out.references.append(await _resolve_pdf(literature, root, pdf, out, app_config, pdf_cache))
    return out


async def reference_context(
    literature: Any,
    root: Path,
    user: UserInputs,
    *,
    app_config: Any = None,
    pdf_cache: PdfCache | None = None,
) -> ResolvedReferences:
    """The prompt data of references resolved earlier (``user.references``): abstracts of the resolved
    works (one lookup each, usually cached) and the visible text of the stored PDFs. Failures leave a
    reference without its text."""
    out = ResolvedReferences(references=list(user.references))
    for ref in user.references:
        if (
            ref.work is not None
            and ref.status in ("resolved", "retracted")
            and ref.work.key not in out.abstracts
        ):
            try:
                work = await literature.get(ref.work.key)
            except Exception:  # context only: a failed lookup leaves the title
                work = None
            if work is not None and work.abstract:
                out.abstracts[ref.work.key] = work.abstract[:MAX_ABSTRACT]
    for pdf in {p.path: p for p in user.pdfs}.values():
        if pdf.path in out.pdf_texts:
            continue
        try:
            text = await asyncio.to_thread(read_reference_pdf, root, pdf, app_config, pdf_cache)
        except (KbIngestError, SourceMissing, OSError):
            continue
        out.pdf_texts[pdf.path] = "\n\n".join(text.pages)[:MAX_PDF_EXCERPT]
    return out


def references_prompt_text(resolved: ResolvedReferences) -> str:
    """The ``papers`` block of the card completion: one entry per reference — ``key — title (year,
    venue)`` with the abstract when known, or what the user gave with its status — and the visible text of
    each PDF in ``<pdf name="…">`` tags. ``none`` when there is nothing."""
    blocks: list[str] = []
    for ref in resolved.references:
        if ref.work is not None:
            details = ", ".join(str(x) for x in (ref.work.year, ref.work.venue) if x)
            block = f"{ref.work.key} — {ref.work.title}" + (f" ({details})" if details else "")
            if ref.status != "resolved":
                block += f" [{ref.status}]"
            if abstract := resolved.abstracts.get(ref.work.key):
                block += f"\nAbstract: {abstract}"
        else:
            block = f"{ref.input} [{ref.status}: not verified]"
        if ref.kind == "pdf" and (excerpt := resolved.pdf_texts.get(ref.pdf_path or "")):
            block += f'\n<pdf name="{escape(ref.input)}">\n{escape(excerpt, quote=False)}\n</pdf>'
        blocks.append(block)
    return "\n\n".join(blocks) or "none"
