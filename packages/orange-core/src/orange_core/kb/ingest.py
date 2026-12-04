"""Loading and chunking knowledge sources (Markdown, plain text, PDF).

Loading
-------
* Markdown / text are decoded as UTF-8 (a UTF-8 BOM is dropped; undecodable bytes raise
  :class:`~orange_core.kb.errors.KbIngestError`). Markdown YAML front matter is removed from the
  indexed text (its ``title`` is used as the document title) — but only when the block between the
  two leading ``---`` lines really is a YAML mapping; any other text there is kept and indexed.
* PDFs go through ``pypdf`` (plan §D8 layer 0 — PyMuPDF is avoided because it is AGPL; pypdf was kept
  over pypdfium2 and pdfminer.six by the M0 P2-10 comparison, docs/dev/PDF-PARSER-BENCH.md), and only
  their **visible** text is indexed (:func:`orange_core.pdftext.visible.extract_visible_text`, see
  "Hidden text" below). Text is extracted page by page; hyphenated line breaks are joined and line breaks
  inside paragraphs are folded (no space between two CJK characters). Encrypted PDFs are tried with an
  empty password and otherwise rejected; PDFs over :data:`KB_MAX_PDF_BYTES` or
  :data:`KB_MAX_PDF_PAGES` are refused (``too_large`` / ``too_many_pages``). **Any** exception pypdf
  raises on a malformed file becomes a :class:`~orange_core.kb.errors.KbIngestError` (one bad file never
  aborts a layer); a page pypdf cannot extract is empty (logged), the others are kept.
* **CID-keyed fonts without ``/ToUnicode``** (XeLaTeX + ctex with the Fandol fonts, ctex's default on
  Linux / WSL, writes Adobe-GB1 fonts with ``Identity-H`` and no ``/ToUnicode``; pypdf alone returns
  garbage code points, some of them digits) are decoded as the review stage's visible text decodes them
  (:mod:`orange_core.pdftext.fonts`): before pypdf extracts a page, such a font of the Adobe-GB1, -CNS1,
  -Japan1, -Korea1 or -KR collection gets an in-memory ``/ToUnicode`` for the codes the page shows (found
  by walking the page's content stream and its forms as pypdf reads them). What still cannot be decoded
  (``Adobe-Identity`` fonts, encodings pypdf does not read, CIDs without text) becomes U+FFFD and is
  reported per font with its pages (:attr:`PdfText.undecodable`, ``Document.undecodable``; the index
  reports the file as ``partly_unreadable``). A PDF without such a font is read by pypdf untouched: its
  text is the same, byte for byte.
* **Tier 1 (MinerU)**: when the optional ``mineru`` component is installed and ``[components]
  pdf_parser`` is ``auto`` (``orange_core.components.pdf.tier1_pdf_parser``), :func:`read_pdf` is given a
  :class:`~orange_core.components.pdf.Tier1Parser` and the text of the pages is MinerU's Markdown (layout
  analysis, reading order, formulas, tables, scanned pages; sanitised like any text, lines not folded) —
  on the pages the hidden-text check allows ("Hidden text" below). :attr:`PdfText.reader` records which
  reader produced the text (:data:`PDF_TEXT_VERSION` for the built-in reader; for tier 1
  ``mineru-<version>+visible-1``, the parser and the hidden-text check: :func:`tier1_reader`). If tier 1 cannot read *the file*, or its text cannot be kept apart from the file's hidden
  text, the built-in reader is used and :attr:`PdfText.tier1_failed` names the tier-1 reader and its
  installation (:attr:`~orange_core.components.pdf.Tier1Parser.attempt_id`), so the index does not retry
  it on every update (only when the file changes or tier 1 is installed again). If tier 1 *itself* is
  unusable (:class:`~orange_core.components.pdf.Tier1Unavailable`: the worker cannot start, the
  component was removed meanwhile…), the built-in reader is used, nothing is recorded against the file
  and :attr:`PdfText.tier1_unavailable` is set: the file is read with tier 1 once it works again.
  Nothing is ever downloaded or installed here.
* **Titles**: the PDF's own metadata title (``/Title``) when it is visible on the first page ("Hidden
  text" below); when that is missing or a placeholder (``Microsoft Word - draft.docx``, ``paper.pdf``,
  ``untitled``: :func:`usable_pdf_title`), the title of a
  :class:`~orange_core.components.pdf.PdfMetadataSource` (GROBID, when installed) if it too is visible on
  the first page (GROBID reads the text layer, hidden text included); else tier 1's title (visible on the
  first page) or its first Markdown heading, the first line of text, the file name. A PDF indexed before
  GROBID was installed gets the GROBID title only when it is read again (the file changes, or the index
  is rebuilt). :func:`read_pdf_best` resolves both helpers from the app settings — the entry point for
  other callers (e.g. parsing reference PDFs into ``references/parsed/``).

Every ``KbIngestError`` carries ``details["reason"]``, one of
:data:`~orange_core.kb.model.INGEST_REASONS` (``encrypted``, ``invalid_pdf``, ``not_utf8``,
``io_error``…), localized as ``kb.ingest.reason.<reason>``.

Hidden text (plan §5.17 item 7, "all ingested PDFs have hidden text removed")
--------------------------------------------------------------------------------
Two layers, both applied before a single character reaches the index (and so an agent), whichever
reader produced the text:

* **Glyphs a reader cannot see.** :func:`read_pdf` always extracts a PDF through
  :func:`orange_core.pdftext.visible.extract_visible_text`, the visible-text extractor the review stage
  uses: text in render mode 3 / 7, transparent, white or near-white on the page or in the colour of the
  fill under it, tiny, outside the page, clipped, covered by later paints, in optional content that is
  off, or that the interpreter cannot place is left out. What was removed (pieces and glyphs per reason,
  pages — never the hidden text itself) is :class:`~orange_core.kb.model.HiddenTextSummary`
  (``Document.hidden``); the index reports such a file as ``hidden_text_removed``. Figure trims
  (``clipped_figure``) are stripped too but not reported. The metadata title of a PDF (``/Title``, which
  a reader never sees on the page) becomes the document title only when it is also visible on the first
  page.
* **Tier 1 cannot be filtered per glyph.** MinerU reads the PDF's text layer too (hidden glyphs
  included) and returns Markdown without glyph positions, so its text cannot be matched glyph by glyph
  against the visible ones. The built-in visible-text extraction is therefore the check for tier 1 as
  well, applied per page: tier 1's text is used only on pages where it found no hidden glyph *and* whose
  neighbours have none (MinerU joins a paragraph that continues on the next page to the previous page);
  on the other pages (:attr:`PdfText.builtin_pages`) the built-in reader's visible text is used. When
  every page is concerned, tier 1 is not run at all; when tier 1 does not return one page per PDF page
  (its page split failed) and the file has hidden text, its text is not used. Either way the file records
  :attr:`PdfText.tier1_failed`. A PDF the visible-text extraction cannot read (encrypted, malformed,
  too large) is not indexed, even when tier 1 could read it. Known limit: text MinerU reads by OCR from
  an image (a scanned page) is not checked — it is what the image shows.
* **Invisible characters.** :func:`sanitize_text` (:mod:`orange_core.pdftext.chars`, re-exported here)
  removes characters that are invisible when the document is read but still reach the model:
  zero-width characters, soft hyphens, bidirectional overrides, Unicode *tag* characters ("ASCII
  smuggling"), every other format (``Cf``) and control (``Cc``) character except newline and tab,
  private-use code points, and every other ``Default_Ignorable_Code_Point``. Markdown and text files
  and tier 1's Markdown get this layer too.

PDFs indexed by an older :data:`PDF_TEXT_VERSION` (before ``visible-1``) are read again by the next
refresh (:func:`pdf_text_changed`): any of them may carry hidden text.

Chunking
--------
Chunks target ``max_tokens`` (default ~800) with ~``overlap_tokens`` (default ~100) of overlap
between consecutive chunks of the same section. Markdown is split at ATX headings (``#`` …
``######``, outside *closed* fenced code blocks — an opening fence that is never closed is treated as
plain text, so one sloppy fence cannot swallow the rest of a document) and a chunk never spans two
sections; a heading with no body
of its own is merged into the next section. Within a section text is packed from sentence-sized
units (paragraph boundaries are kept); over-long sentences are cut at token boundaries and a single
over-long word (e.g. a base64 blob) is cut into character slices, so **no chunk exceeds**
``max_tokens``. PDF chunks record their first / last page.

Token counting is a deterministic, tokenizer-free estimate (:func:`count_tokens`): every CJK
character (Han, kana, Hangul) counts as one token, a Latin/Greek/Cyrillic/digit word as
``1 + (len - 1) // 6`` tokens, any other non-space character as one token, whitespace as none.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, Field, model_validator

from orange_core.kb.errors import KbIngestError, KbUnsupportedFile
from orange_core.kb.model import Chunk, Document, HiddenTextSummary, KbLayer, MediaType
from orange_core.pdftext.chars import hidden_character_kind, sanitize_text
from orange_core.pdftext.errors import PdfUnreadable
from orange_core.pdftext.fonts import UndecodableFont

if TYPE_CHECKING:
    from orange_core.components.pdf import PdfMetadataSource, Tier1Parser
    from orange_core.config import AppConfig

__all__ = [
    "CHUNKER_VERSION",
    "KB_MAX_PDF_BYTES",
    "KB_MAX_PDF_PAGES",
    "PDF_TEXT_VERSION",
    "SUPPORTED_SUFFIXES",
    "ChunkingOptions",
    "LoadedSource",
    "PdfText",
    "chunk_source",
    "count_tokens",
    "extract_pdf_pages",
    "hidden_character_kind",
    "ingest_file",
    "is_cjk",
    "is_tier1_reader",
    "load_source",
    "media_type_for",
    "pdf_text_changed",
    "read_pdf",
    "read_pdf_best",
    "sanitize_text",
    "split_markdown_sections",
    "tier1_attempt_id",
    "tier1_available",
    "tier1_checked",
    "tier1_reader",
    "usable_pdf_title",
]

log = logging.getLogger(__name__)

#: Bump when chunk boundaries change; a different value makes an index ``needs_rebuild``.
CHUNKER_VERSION = "md-heading-v2"
#: The version of the text :func:`read_pdf` extracts, recorded per indexed PDF. A PDF indexed by an
#: older version is read again when this version reads it differently (:func:`pdf_text_changed`).
#: ``cid-1``: Type 0 fonts without ``/ToUnicode`` decoded through their character collection.
#: ``visible-1``: only the visible glyphs (plan §5.17 item 7): every older PDF is read again.
PDF_TEXT_VERSION = "visible-1"
#: Larger PDFs are not indexed (``too_large``): the visible-text interpreter holds the whole file.
KB_MAX_PDF_BYTES = 64 * 1024 * 1024
#: PDFs with more pages are not indexed (``too_many_pages``).
KB_MAX_PDF_PAGES = 2000

SUPPORTED_SUFFIXES: dict[str, MediaType] = {
    ".md": MediaType.MARKDOWN,
    ".markdown": MediaType.MARKDOWN,
    ".txt": MediaType.TEXT,
    ".pdf": MediaType.PDF,
}

# --- character classes ------------------------------------------------------------------------

_CJK_RANGES = (
    "⺀-⿟"  # CJK radicals, Kangxi radicals
    "぀-ヿ"  # Hiragana, Katakana
    "㄀-ㄯ"  # Bopomofo
    "㄰-㆏"  # Hangul compatibility jamo
    "ㇰ-ㇿ"  # Katakana phonetic extensions
    "㐀-䶿"  # CJK extension A
    "一-鿿"  # CJK unified ideographs
    "가-힯"  # Hangul syllables
    "豈-﫿"  # CJK compatibility ideographs
    "\U00020000-\U0003134f"  # CJK extensions B–G
)
_CJK_CHAR = f"[{_CJK_RANGES}]"
_CJK_RE = re.compile(_CJK_CHAR)
# One "atom" of text: a CJK character, a word (letters/digits, never containing CJK), a whitespace
# run, or any other single character.
_ATOM_RE = re.compile(rf"{_CJK_CHAR}|(?:(?!{_CJK_CHAR})[^\W_])+|\s+|.", re.DOTALL)


def is_cjk(ch: str) -> bool:
    """True for a single Han / kana / Hangul character."""
    return bool(_CJK_RE.fullmatch(ch))


def _atom_tokens(atom: str) -> int:
    if atom.isspace():
        return 0
    if len(atom) == 1:
        return 1
    return 1 + (len(atom) - 1) // 6


def count_tokens(text: str) -> int:
    """Approximate token count, CJK-aware (see module docstring). Deterministic and fast."""
    return sum(_atom_tokens(m.group(0)) for m in _ATOM_RE.finditer(text))


# --- loading ----------------------------------------------------------------------------------


def media_type_for(path: Path | str) -> MediaType | None:
    """Media type from the file suffix (case-insensitive), ``None`` if unsupported."""
    return SUPPORTED_SUFFIXES.get(Path(path).suffix.lower())


@dataclass
class LoadedSource:
    """A loaded file: sanitised text (``pages`` for PDFs) and a title."""

    media_type: MediaType
    text: str
    title: str = ""
    pages: list[str] | None = None
    undecodable: list[UndecodableFont] = field(default_factory=list)
    """PDF fonts whose glyphs could not be decoded (U+FFFD in the text; :attr:`PdfText.undecodable`)."""
    hidden: HiddenTextSummary | None = None
    """PDFs: what was left out because a reader cannot see it (:attr:`PdfText.hidden`)."""
    pdf_reader: str | None = None
    """PDFs: the reader that produced the text (:attr:`PdfText.reader`)."""
    pdf_tier1_failed: str | None = None
    """PDFs: the tier-1 parser and installation whose text is not used for the file
    (:attr:`PdfText.tier1_failed`)."""


_FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\n(?P<meta>.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)


def _decode(data: bytes, path: Path) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise KbIngestError(
            f"{path.name} is not UTF-8 text", details={"path": str(path), "reason": "not_utf8"}
        ) from exc


_FRONT_MATTER_MAX = 64 * 1024


def _front_matter_mapping(block: str) -> dict[Any, Any] | None:
    """The YAML mapping in a front matter block, ``None`` if the block is not a YAML mapping."""
    if len(block) > _FRONT_MATTER_MAX:
        return None
    try:
        data = yaml.safe_load(block)
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _fold_pdf_lines(page: str) -> str:
    """Join hyphenated line breaks and fold line breaks inside paragraphs (blank lines are kept)."""
    page = re.sub(r"(?<=[^\W\d_])-\n(?=[a-z])", "", page)
    paragraphs = re.split(r"\n[ \t]*\n", page)
    folded = []
    for para in paragraphs:
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        if not lines:
            continue
        out = lines[0]
        for ln in lines[1:]:
            if out and is_cjk(out[-1]) and is_cjk(ln[0]):
                out += ln
            else:
                out += " " + ln
        folded.append(out)
    return "\n\n".join(folded)


@dataclass
class PdfText:
    """What :func:`read_pdf` extracts from a PDF."""

    pages: list[str]
    """Sanitised **visible** text of every page: the built-in reader's (line breaks folded) or, on pages
    without hidden text, the tier-1 parser's Markdown (module docstring, "Hidden text")."""
    title: str = ""
    """The document title (module docstring, "Titles"; '' if none was found)."""
    metadata_title: str = ""
    """The title in the PDF's own document information, sanitised ('' if none). A reader never sees it on
    a page: it becomes :attr:`title` only when it is also visible on the first page."""
    undecodable: list[UndecodableFont] = field(default_factory=list)
    """Fonts whose glyphs could not be decoded, with their pages: U+FFFD stands there in ``pages`` (the
    text is incomplete). Only the pages whose text is the built-in reader's count."""
    hidden: HiddenTextSummary | None = None
    """What was removed because a reader cannot see it (``None``: nothing) — whichever reader produced
    :attr:`pages`."""
    reader: str = PDF_TEXT_VERSION
    """Which reader produced :attr:`pages`: :data:`PDF_TEXT_VERSION` (the built-in visible-text reader) or
    the tier-1 parser (:func:`tier1_reader`, ``mineru-4.2.3+visible-1``; then :attr:`builtin_pages` may
    still be the built-in reader's)."""
    builtin_pages: list[int] = field(default_factory=list)
    """Tier 1 read the file, but these 1-based pages are the built-in reader's text: they have hidden text,
    or are next to a page that has (module docstring, "Hidden text")."""
    tier1_failed: str | None = None
    """The tier-1 parser (its ``attempt_id``) whose text is not used for this file: it could not read it,
    or its text could not be kept apart from the file's hidden text (the built-in reader's text is used
    instead; not retried until the file changes or tier 1 is installed again)."""
    tier1_unavailable: bool = False
    """Tier 1 was wanted but is unusable right now (not this file's fault; the built-in reader's text is
    used and nothing is recorded against the file)."""


_PDF_REASONS = frozenset({"encrypted", "invalid_pdf", "too_large", "too_many_pages"})


def _visible_title(title: str, first_page: str) -> str:
    """``title`` if it is visible on the first page (whitespace and case normalised), else ''."""
    want = " ".join(title.split()).casefold()
    if not want:
        return ""
    return title if want in " ".join(first_page.split()).casefold() else ""


def read_pdf(
    path: Path, *, tier1: Tier1Parser | None = None, metadata: PdfMetadataSource | None = None
) -> PdfText:
    """The visible text of every page of a PDF, its title and what was removed or could not be decoded
    (module docstring).

    The built-in visible-text reader always reads the file first: it is the hidden-text check of every
    reader. ``tier1``: a tier-1 parser (MinerU) whose text is used for the pages where that check found
    no hidden text (and that are not next to such a page); when it cannot read the file, or its pages
    cannot be kept apart from hidden text, the built-in reader's text is used and
    :attr:`PdfText.tier1_failed` is set; when it is unusable altogether
    (:class:`~orange_core.components.pdf.Tier1Unavailable`) :attr:`PdfText.tier1_unavailable` is set
    instead. ``metadata``: a source of bibliographic data (GROBID) whose title is used when the PDF has no
    usable visible title of its own, if that title is visible on the first page (module docstring,
    "Titles"). Raises :class:`~orange_core.kb.errors.KbIngestError` (``io_error``, ``encrypted``,
    ``invalid_pdf``, ``too_large``, ``too_many_pages``) from the built-in reader — also when tier 1 could
    have read the file: text that cannot be checked for hidden text is not indexed."""
    visible = _read_pdf_visible(path)
    pdf, tier1_title = _with_tier1(path, visible, tier1) if tier1 is not None else (visible, "")
    first_visible = visible.pages[0] if visible.pages else ""
    if metadata is not None and not usable_pdf_title(pdf.title):
        try:
            header = metadata.header(path)
        except Exception as exc:  # the protocol says "never raises"; one bad source must not fail an ingest
            log.warning("%s could not read the metadata of %s: %s", getattr(metadata, "source_id", "?"), path, exc)
            header = None
        title = sanitize_text(header.title).strip() if header is not None and header.title else ""
        if title and _visible_title(title, first_visible):
            pdf.title = title[:500]
        elif title:
            log.info("%s: the metadata source's title is not visible on the first page; not used", path)
    if not pdf.title and is_tier1_reader(pdf.reader):
        pdf.title = (_visible_title(tier1_title, first_visible) or _markdown_title(pdf.pages))[:500]
    return pdf


def read_pdf_best(path: Path, app_config: AppConfig | None = None) -> PdfText:
    """:func:`read_pdf` with the tier-1 parser and the metadata source the app settings and the installed
    components give (``[components] pdf_parser`` / ``pdf_metadata``). The entry point for code outside the
    knowledge base, e.g. parsing reference PDFs into ``references/parsed/``. Never downloads anything."""
    from orange_core.components.grobid import pdf_metadata_source
    from orange_core.components.pdf import tier1_pdf_parser

    return read_pdf(
        path, tier1=tier1_pdf_parser(app_config), metadata=pdf_metadata_source(app_config)
    )


_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(?P<text>.+?)\s*#*\s*$")


def _markdown_title(pages: list[str]) -> str:
    """The first Markdown heading of the first pages, else their first line of plain text (image
    links, tables and HTML lines skipped); ``""`` when there is none."""
    first_line = ""
    for page in pages[:3]:
        for line in page.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            m = _MD_HEADING_RE.match(stripped)
            if m:
                return m.group("text").strip()[:200]
            if not first_line and not stripped.startswith(("![", "|", "<", "$$", "```")):
                first_line = stripped[:200]
    return first_line


def _guarded_pages(visible: PdfText) -> set[int]:
    """1-based pages whose text must be the built-in reader's when tier 1 reads the file: every page with
    glyphs the visible-text check removed, and the pages next to it (module docstring, "Hidden text").
    Every page when hidden glyphs were found but not where. Figure trims (``clipped_figure``, not reported
    as hidden text) count too, deliberately: tier 1 reads the text layer without the clip
    (``docs/dev/COMPONENTS.md``, "Trimmed figures count as hidden text for tier 1")."""
    hidden = visible.hidden
    count = len(visible.pages)
    if hidden is None or not hidden.pieces:
        return set()  # nothing hidden, or invisible characters only (sanitize_text removes them anyway)
    if not hidden.pages:
        return set(range(1, count + 1))
    out: set[int] = set()
    for page in hidden.pages:
        out.update(p for p in (page - 1, page, page + 1) if 1 <= p <= count)
    return out


def _with_tier1(path: Path, visible: PdfText, tier1: Tier1Parser) -> tuple[PdfText, str]:
    """``visible`` (the built-in reader's :class:`PdfText`) with the tier-1 parser's text on every page the
    hidden-text check allows (:func:`read_pdf`), and the title the parser gave (sanitised, '' if none)."""
    from orange_core.components.pdf import Tier1Unavailable

    guarded = _guarded_pages(visible)
    count = len(visible.pages)
    if count and len(guarded) >= count:
        log.info("%s has hidden text on or next to every page; %s is not used for it", path, tier1.reader_id)
        visible.tier1_failed = tier1_attempt_id(tier1)
        return visible, ""
    try:
        result = tier1.parse(path)
        pages = [sanitize_text(page).strip() for page in result.pages]
        if not any(pages):
            raise ValueError("the tier-1 parser found no text")
    except Exception as exc:  # tier 1 is an optional extra: the built-in reader is always there
        if isinstance(exc, Tier1Unavailable):
            log.info("%s is unavailable (%s); reading %s with the built-in reader", tier1.reader_id, exc, path)
            visible.tier1_unavailable = True
        else:
            log.warning("%s could not read %s (%s); using the built-in reader", tier1.reader_id, path, exc)
            visible.tier1_failed = tier1_attempt_id(tier1)
        return visible, ""
    if guarded:
        if len(pages) != count:
            # tier 1's pages are not the PDF's pages: its text cannot be kept apart from the hidden text
            log.info(
                "%s has hidden text and %s gave %d page(s) for its %d: the built-in reader's text is used",
                path,
                tier1.reader_id,
                len(pages),
                count,
            )
            visible.tier1_failed = tier1_attempt_id(tier1)
            return visible, ""
        pages = [visible.pages[i] if i + 1 in guarded else page for i, page in enumerate(pages)]
        log.info(
            "%s: pages %s have hidden text or are next to it; the built-in reader's text is used there",
            path,
            ", ".join(str(p) for p in sorted(guarded)),
        )
    undecodable = []
    for font in visible.undecodable:
        on = [p for p in font.pages if p in guarded]
        if on:
            undecodable.append(font.model_copy(update={"pages": on}))
    pdf = PdfText(
        pages=pages,
        title=visible.title,  # the metadata title when it is visible on the first page
        metadata_title=visible.metadata_title,
        undecodable=undecodable,
        hidden=visible.hidden,
        reader=tier1_reader(tier1),
        builtin_pages=sorted(guarded),
    )
    return pdf, sanitize_text(result.title or "").strip()


def _read_pdf_visible(path: Path) -> PdfText:
    """The built-in reader: the visible text of every page (:mod:`orange_core.pdftext.visible`)."""
    from orange_core.pdftext.visible import extract_visible_text

    try:
        size = path.stat().st_size
        if size > KB_MAX_PDF_BYTES:
            raise KbIngestError(
                f"{path.name} is larger than {KB_MAX_PDF_BYTES} bytes",
                details={"path": str(path), "reason": "too_large", "max": KB_MAX_PDF_BYTES},
            )
        data = path.read_bytes()
    except OSError as exc:
        raise KbIngestError(f"{path.name}: {exc}", details={"path": str(path), "reason": "io_error"}) from exc
    try:
        visible = extract_visible_text(
            data, max_pages=KB_MAX_PDF_PAGES, max_bytes=KB_MAX_PDF_BYTES, samples=False
        )
    except PdfUnreadable as exc:
        reason = str(exc.details.get("reason") or "invalid_pdf")
        if reason not in _PDF_REASONS:
            reason = "invalid_pdf"
        details: dict[str, Any] = {"path": str(path), "reason": reason}
        for key in ("pages", "max"):
            if key in exc.details:
                details[key] = exc.details[key]
        raise KbIngestError(f"{path.name}: {exc.message}", details=details) from exc
    pages = [_fold_pdf_lines(page) for page in visible.pages]
    report = visible.report
    hidden = None
    if report.stripped:
        hidden = HiddenTextSummary(
            pieces=dict(report.pieces),
            glyphs=dict(report.glyphs),
            characters=dict(report.characters),
            pages=list(report.pages_affected),
        )
        log.info(
            "%s: removed hidden text (%d piece(s), %d invisible character(s)) before indexing",
            path,
            report.total_pieces,
            report.total_characters,
        )
    meta_title = sanitize_text(visible.metadata_title).strip()
    title = _visible_title(meta_title, pages[0] if pages else "")
    undecodable = list(report.undecodable)
    if undecodable:
        log.warning(
            "%s: the text of %d glyph(s) could not be decoded (fonts: %s)",
            path,
            sum(f.glyphs for f in undecodable),
            ", ".join(sorted({f.font for f in undecodable})),
        )
    return PdfText(pages=pages, title=title, metadata_title=meta_title, undecodable=undecodable, hidden=hidden)


#: Reader ids of the tier-1 parsers (``orange_core.components.pdf``): ``mineru-<version>``.
TIER1_READER_PREFIXES = ("mineru-",)


def is_tier1_reader(reader: str | None) -> bool:
    """Whether ``reader`` (a recorded :attr:`PdfText.reader`) names a tier-1 parser."""
    return bool(reader) and str(reader).startswith(TIER1_READER_PREFIXES)


def tier1_reader(tier1: Tier1Parser) -> str:
    """What a PDF read by tier 1 records as its reader (:attr:`PdfText.reader`): the parser's ``reader_id``
    and the hidden-text check that chose its pages, ``mineru-4.2.3+visible-1`` — a new
    :data:`PDF_TEXT_VERSION` reads such PDFs again too."""
    return f"{tier1.reader_id}+{PDF_TEXT_VERSION}"


def tier1_checked(reader: str | None) -> bool:
    """Whether a recorded tier-1 ``reader`` was checked by today's hidden-text check (:func:`tier1_reader`)."""
    return is_tier1_reader(reader) and str(reader).endswith(f"+{PDF_TEXT_VERSION}")


def tier1_attempt_id(tier1: Tier1Parser) -> str:
    """What a file whose tier-1 text is not used records (``attempt_id``; ``reader_id`` for parsers without
    one)."""
    return str(getattr(tier1, "attempt_id", None) or tier1.reader_id)


def tier1_available(tier1: Tier1Parser) -> bool:
    """Whether tier 1 is worth trying now (``True`` for parsers without ``available()``; never raises)."""
    check = getattr(tier1, "available", None)
    if check is None:
        return True
    try:
        return bool(check())
    except Exception:  # pragma: no cover - defensive
        return False


_PLACEHOLDER_TITLE_RE = re.compile(
    r"""^(?:
        microsoft\s+(?:word|powerpoint|excel)\s+-\s.*      # "Microsoft Word - draft.docx"
      | .*\S\.(?:docx?|pdf|tex|dvi|rtf|odt|ps|pptx?)      # a file name
      | untitled(?:\s+document)?
    )$""",
    re.IGNORECASE | re.VERBOSE,
)


def usable_pdf_title(title: str) -> bool:
    """Whether a PDF's title is a real title: not empty and not a placeholder a program wrote
    (``Microsoft Word - draft.docx``, a file name such as ``main.tex`` or ``paper.pdf``, ``untitled``)."""
    title = title.strip()
    return bool(title) and _PLACEHOLDER_TITLE_RE.match(title) is None


def pdf_text_changed(path: Path, version: str | None) -> bool:
    """Whether the PDF ``path``, indexed with the PDF text ``version`` (``None``: before versions were
    recorded), must be read again by :func:`read_pdf`. Every version older than ``visible-1`` indexed text
    a reader cannot see, so such a PDF is always read again (``path`` is kept for the signature)."""
    return version != PDF_TEXT_VERSION


def extract_pdf_pages(path: Path) -> tuple[list[str], str]:
    """Sanitised text of every page of a PDF and the document title from its metadata ('' if none)
    (:func:`read_pdf` without the report of what could not be decoded)."""
    pdf = read_pdf(path)
    return pdf.pages, pdf.title


def _first_line_title(text: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:200]
    return ""


def load_source(
    path: Path, *, tier1: Tier1Parser | None = None, metadata: PdfMetadataSource | None = None
) -> LoadedSource:
    """Load and sanitise one supported file (raises ``KbUnsupportedFile`` / ``KbIngestError``).
    ``tier1`` / ``metadata`` are used for PDFs (:func:`read_pdf`)."""
    media_type = media_type_for(path)
    if media_type is None:
        raise KbUnsupportedFile(
            f"{path.name}: unsupported file type", details={"path": str(path), "reason": "unsupported"}
        )
    if media_type is MediaType.PDF:
        pdf = read_pdf(path, tier1=tier1, metadata=metadata)
        title = pdf.title or next((_first_line_title(p) for p in pdf.pages if p.strip()), "") or path.stem
        return LoadedSource(
            media_type=media_type,
            text="\x0c".join(pdf.pages),
            title=title,
            pages=pdf.pages,
            undecodable=pdf.undecodable,
            hidden=pdf.hidden,
            pdf_reader=pdf.reader,
            pdf_tier1_failed=pdf.tier1_failed,
        )
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise KbIngestError(f"{path.name}: {exc}", details={"path": str(path), "reason": "io_error"}) from exc
    text = sanitize_text(_decode(raw, path))
    title = ""
    if media_type is MediaType.MARKDOWN:
        m = _FRONT_MATTER_RE.match(text)
        meta = _front_matter_mapping(m.group("meta")) if m else None
        if m and meta is not None:  # only real YAML front matter is dropped; other text is indexed
            raw_title = meta.get("title")
            if isinstance(raw_title, (str, int, float)) and str(raw_title).strip():
                title = str(raw_title).strip()
            text = text[m.end() :].lstrip("\n")
        if not title:
            h1 = re.search(r"^ {0,3}#[ \t]+(.+?)[ \t#]*$", text, re.MULTILINE)
            title = h1.group(1).strip() if h1 else ""
    return LoadedSource(media_type=media_type, text=text, title=title or path.stem)


# --- chunking ---------------------------------------------------------------------------------


class ChunkingOptions(BaseModel):
    """Chunk size targets (approximate tokens, :func:`count_tokens`)."""

    max_tokens: int = Field(default=800, ge=32, le=8192)
    overlap_tokens: int = Field(default=100, ge=0)

    @model_validator(mode="after")
    def _overlap_below_max(self) -> ChunkingOptions:
        if self.overlap_tokens >= self.max_tokens // 2:
            raise ValueError("overlap_tokens must be less than half of max_tokens")
        return self

    @property
    def piece_tokens(self) -> int:
        """Longest unit before a sentence is cut (≤ overlap so the overlap can carry ≥ 1 unit)."""
        return max(16, min(self.max_tokens // 4, self.overlap_tokens or self.max_tokens // 4))

    def fingerprint(self) -> str:
        return f"{CHUNKER_VERSION}:{self.max_tokens}:{self.overlap_tokens}"


@dataclass
class _Unit:
    text: str  # original text, including trailing whitespace / paragraph break
    tokens: int
    page: int | None = None


@dataclass
class _Section:
    heading_path: list[str]
    units: list[_Unit] = field(default_factory=list)
    has_body: bool = False


_HEADING_RE = re.compile(r"^ {0,3}(?P<hashes>#{1,6})[ \t]+(?P<title>.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")
# Sentence end: CJK terminal punctuation (no space needed) or . ! ? ; followed by whitespace; closing
# quotes/brackets stay with the sentence. Newlines also end a unit.
_BOUNDARY_RE = re.compile(r"[。！？；]+[”’」』）\)]*[ \t]*|[.!?;]+[\"'”’\)\]]*(?:[ \t]+|(?=\n))|\n+")


def _split_sentences(text: str) -> list[str]:
    pieces: list[str] = []
    start = 0
    for m in _BOUNDARY_RE.finditer(text):
        end = m.end()
        if end > start:
            pieces.append(text[start:end])
            start = end
    if start < len(text):
        pieces.append(text[start:])
    return pieces


def _hard_split(text: str, limit: int) -> list[str]:
    """Cut ``text`` at atom boundaries into pieces of at most ``limit`` tokens; a single word longer
    than ``limit`` tokens is cut into slices of ``6 * limit`` characters (``limit`` tokens each)."""
    pieces: list[str] = []
    buf: list[str] = []
    used = 0
    for m in _ATOM_RE.finditer(text):
        atom = m.group(0)
        cost = _atom_tokens(atom)
        if cost > limit:  # only a word can cost more than one token
            if buf:
                pieces.append("".join(buf))
                buf, used = [], 0
            step = 6 * limit  # a word of n characters costs 1 + (n - 1) // 6 tokens
            pieces.extend(atom[i : i + step] for i in range(0, len(atom), step))
            continue
        if buf and used + cost > limit:
            pieces.append("".join(buf))
            buf, used = [], 0
        buf.append(atom)
        used += cost
    if buf:
        pieces.append("".join(buf))
    return pieces


def _units_from_paragraph(paragraph: str, page: int | None, limit: int) -> list[_Unit]:
    units: list[_Unit] = []
    for sentence in _split_sentences(paragraph):
        tokens = count_tokens(sentence)
        if tokens > limit:
            for piece in _hard_split(sentence, limit):
                units.append(_Unit(piece, count_tokens(piece), page))
        elif sentence:
            units.append(_Unit(sentence, tokens, page))
    if units:
        units[-1].text = units[-1].text.rstrip() + "\n\n"
    return units


def _paragraphs(text: str) -> list[str]:
    return [p for p in re.split(r"\n[ \t]*\n", text) if p.strip()]


def _fence_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """``(first, last)`` line indices (inclusive) of the *closed* fenced code blocks in ``lines``.

    A fence closes at the next fence line of the same character that is at least as long. An
    opening fence that is never closed is plain text (headings after it are still headings). Runs
    in linear time: a suffix maximum of fence lengths decides "never closed" without scanning.
    """
    info: list[tuple[str, int] | None] = []
    for line in lines:
        m = _FENCE_RE.match(line)
        info.append((m.group("fence")[0], len(m.group("fence"))) if m else None)
    n = len(lines)
    longest_after: dict[str, list[int]] = {"`": [0] * (n + 1), "~": [0] * (n + 1)}
    for i in range(n - 1, -1, -1):
        for ch, arr in longest_after.items():
            arr[i] = arr[i + 1]
            item = info[i]
            if item is not None and item[0] == ch and item[1] > arr[i]:
                arr[i] = item[1]
    blocks: list[tuple[int, int]] = []
    i = 0
    while i < n:
        item = info[i]
        if item is None or longest_after[item[0]][i + 1] < item[1]:
            i += 1  # not a fence, or a fence that is never closed (plain text)
            continue
        ch, length = item
        j = i + 1
        while True:
            closer = info[j]
            if closer is not None and closer[0] == ch and closer[1] >= length:
                break
            j += 1
        blocks.append((i, j))
        i = j + 1
    return blocks


def _in_fence_mask(lines: list[str]) -> list[bool]:
    mask = [False] * len(lines)
    for first, last in _fence_blocks(lines):
        for k in range(first, last + 1):
            mask[k] = True
    return mask


def split_markdown_sections(text: str) -> list[tuple[list[str], str, bool]]:
    """Split Markdown into ``(heading_path, section_text, has_body)`` at ATX headings outside closed
    code fences. ``section_text`` starts with the heading line itself (empty path for a preamble)."""
    sections: list[tuple[list[str], list[str], bool]] = []
    stack: list[tuple[int, str]] = []
    current_path: list[str] = []
    lines_buf: list[str] = []
    body = False
    lines = text.split("\n")
    in_fence = _in_fence_mask(lines)
    for idx, line in enumerate(lines):
        if in_fence[idx]:
            lines_buf.append(line)
            body = True
            continue
        hm = _HEADING_RE.match(line)
        if hm and hm.group("title").strip():
            if lines_buf:
                sections.append((current_path, lines_buf, body))
            level = len(hm.group("hashes"))
            title = hm.group("title").strip()
            stack = [(lvl, t) for lvl, t in stack if lvl < level]
            stack.append((level, title))
            current_path = [t for _, t in stack]
            lines_buf = [line]
            body = False
            continue
        lines_buf.append(line)
        if line.strip():
            body = True
    if lines_buf:
        sections.append((current_path, lines_buf, body))
    return [(path, "\n".join(buf), has_body) for path, buf, has_body in sections]


def _markdown_sections(text: str, limit: int) -> list[_Section]:
    raw_sections = split_markdown_sections(text)
    sections: list[_Section] = []
    carry: list[_Unit] = []
    for path, section_text, has_body in raw_sections:
        units = carry + _markdown_units(section_text, limit)
        if not has_body:
            # Heading without a body (e.g. a title directly followed by a sub-heading): merge forward.
            carry = units
            continue
        carry = []
        sections.append(_Section(heading_path=list(path), units=units, has_body=True))
    if carry:
        path = raw_sections[-1][0] if raw_sections else []
        sections.append(_Section(heading_path=list(path), units=carry, has_body=False))
    return sections


def _markdown_units(section_text: str, limit: int) -> list[_Unit]:
    """Paragraph/sentence units; closed fenced code blocks stay whole unless longer than ``limit``
    (then cut at line / token boundaries). An unclosed fence is ordinary text."""
    units: list[_Unit] = []

    def flush_text(lines: list[str]) -> None:
        for para in _paragraphs("\n".join(lines)):
            units.extend(_units_from_paragraph(para, None, limit))

    lines = section_text.split("\n")
    pos = 0
    for first, last in _fence_blocks(lines):
        flush_text(lines[pos:first])
        code = "\n".join(lines[first : last + 1])
        tokens = count_tokens(code)
        if tokens > limit:
            units.extend(_Unit(piece, count_tokens(piece)) for piece in _hard_split_lines(code, limit))
        else:
            units.append(_Unit(code + "\n\n", tokens))
        pos = last + 1
    flush_text(lines[pos:])
    return units


def _hard_split_lines(code: str, limit: int) -> list[str]:
    pieces: list[str] = []
    buf: list[str] = []
    used = 0
    for line in code.split("\n"):
        cost = count_tokens(line)
        if cost > limit:
            if buf:
                pieces.append("\n".join(buf) + "\n")
                buf, used = [], 0
            pieces.extend(_hard_split(line + "\n", limit))
            continue
        if buf and used + cost > limit:
            pieces.append("\n".join(buf) + "\n")
            buf, used = [], 0
        buf.append(line)
        used += cost
    if buf:
        pieces.append("\n".join(buf) + "\n\n")
    return pieces


def _pack(units: list[_Unit], options: ChunkingOptions) -> list[list[_Unit]]:
    """Greedy packing into ≤ max_tokens groups; each group after the first starts with the trailing
    units (≤ overlap_tokens) of the previous one."""
    groups: list[list[_Unit]] = []
    current: list[_Unit] = []
    used = 0
    fresh = 0  # tokens in ``current`` that are not overlap copied from the previous group
    for unit in units:
        if current and used + unit.tokens > options.max_tokens and fresh > 0:
            groups.append(current)
            tail: list[_Unit] = []
            tail_tokens = 0
            for prev in reversed(current):
                if tail_tokens + prev.tokens > options.overlap_tokens:
                    break
                tail.insert(0, prev)
                tail_tokens += prev.tokens
            if tail_tokens + unit.tokens > options.max_tokens:
                tail, tail_tokens = [], 0
            current, used, fresh = tail, tail_tokens, 0
        current.append(unit)
        used += unit.tokens
        fresh += unit.tokens
    if current and (fresh > 0 or not groups):
        groups.append(current)
    return groups


@dataclass
class _ChunkDraft:
    text: str
    heading_path: list[str]
    page_start: int | None
    page_end: int | None
    tokens: int


def chunk_source(source: LoadedSource, options: ChunkingOptions | None = None) -> list[_ChunkDraft]:
    """Chunk a loaded source (see module docstring). Returns drafts in document order."""
    opts = options or ChunkingOptions()
    limit = opts.piece_tokens
    sections: list[_Section]
    if source.media_type is MediaType.MARKDOWN:
        sections = _markdown_sections(source.text, limit)
    elif source.media_type is MediaType.PDF:
        units: list[_Unit] = []
        for number, page in enumerate(source.pages or [], start=1):
            for para in _paragraphs(page):
                units.extend(_units_from_paragraph(para, number, limit))
        sections = [_Section(heading_path=[], units=units, has_body=True)]
    else:
        units = []
        for para in _paragraphs(source.text):
            units.extend(_units_from_paragraph(para, None, limit))
        sections = [_Section(heading_path=[], units=units, has_body=True)]

    drafts: list[_ChunkDraft] = []
    for section in sections:
        for group in _pack(section.units, opts):
            text = "".join(u.text for u in group).strip()
            if not text:
                continue
            pages = [u.page for u in group if u.page is not None]
            drafts.append(
                _ChunkDraft(
                    text=text,
                    heading_path=section.heading_path,
                    page_start=min(pages) if pages else None,
                    page_end=max(pages) if pages else None,
                    tokens=count_tokens(text),
                )
            )
    return drafts


def ingest_file(
    path: Path,
    *,
    layer: KbLayer,
    relpath: str,
    content_sha256: str,
    pack_id: str | None = None,
    options: ChunkingOptions | None = None,
    tier1: Tier1Parser | None = None,
    metadata: PdfMetadataSource | None = None,
) -> tuple[Document, list[Chunk]]:
    """Load + chunk one file into a :class:`Document` and its :class:`Chunk` list (``tier1`` /
    ``metadata``: :func:`read_pdf`)."""
    source = load_source(path, tier1=tier1, metadata=metadata)
    doc_id = f"{layer.value}:{relpath}"
    document = Document(
        doc_id=doc_id,
        layer=layer,
        relpath=relpath,
        pack_id=pack_id,
        media_type=source.media_type,
        title=source.title,
        content_sha256=content_sha256,
        pages=len(source.pages) if source.pages is not None else None,
        text=source.text,
        undecodable=list(source.undecodable),
        hidden=source.hidden,
        pdf_text=source.pdf_reader,
        pdf_tier1_failed=source.pdf_tier1_failed,
    )
    chunks = [
        Chunk(
            chunk_id=f"{doc_id}#{i:04d}",
            doc_id=doc_id,
            ordinal=i,
            text=d.text,
            heading_path=d.heading_path,
            page_start=d.page_start,
            page_end=d.page_end,
            token_count=d.tokens,
        )
        for i, d in enumerate(chunk_source(source, options))
    ]
    return document, chunks
