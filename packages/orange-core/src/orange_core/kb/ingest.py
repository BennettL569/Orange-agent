"""Loading and chunking knowledge sources (Markdown, plain text, PDF).

Loading
-------
* Markdown / text are decoded as UTF-8 (a UTF-8 BOM is dropped; undecodable bytes raise
  :class:`~orange_core.kb.errors.KbIngestError`). Markdown YAML front matter is removed from the
  indexed text (its ``title`` is used as the document title) — but only when the block between the
  two leading ``---`` lines really is a YAML mapping; any other text there is kept and indexed.
* PDFs go through ``pypdf`` (plan §D8 layer 0 — PyMuPDF is avoided because it is AGPL; pypdf was kept
  over pypdfium2 and pdfminer.six by the M0 P2-10 comparison, docs/dev/PDF-PARSER-BENCH.md). Text is
  extracted page by page; hyphenated line breaks are joined and line breaks inside paragraphs are
  folded (no space between two CJK characters). Encrypted PDFs are tried with an empty password and
  otherwise rejected. **Any** exception pypdf raises on a malformed file becomes a
  :class:`~orange_core.kb.errors.KbIngestError` (one bad file never aborts a layer); a page pypdf cannot
  extract is empty (logged), the others are kept.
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
  :class:`~orange_core.components.pdf.Tier1Parser` and the text of every page is MinerU's Markdown
  (layout analysis, reading order, formulas, tables; sanitised like any text, lines not folded).
  :attr:`PdfText.reader` records which reader produced the text (:data:`PDF_TEXT_VERSION` for the
  built-in reader, ``mineru-<version>`` for tier 1). If tier 1 cannot read *the file*, the built-in
  reader is used and :attr:`PdfText.tier1_failed` names the tier-1 reader and its installation
  (:attr:`~orange_core.components.pdf.Tier1Parser.attempt_id`), so the index does not retry it on every
  update (only when the file changes or tier 1 is installed again). If tier 1 *itself* is unusable
  (:class:`~orange_core.components.pdf.Tier1Unavailable`: the worker cannot start, the component was
  removed meanwhile…), the built-in reader is used, nothing is recorded against the file and
  :attr:`PdfText.tier1_unavailable` is set: the file is read with tier 1 once it works again. Nothing is
  ever downloaded or installed here.
* **Titles**: the PDF's own metadata title when it is usable (not empty and not a placeholder such as
  ``Microsoft Word - draft.docx``, ``paper.pdf`` or ``untitled``: :func:`usable_pdf_title`); else the
  title of a :class:`~orange_core.components.pdf.PdfMetadataSource` (GROBID, when installed); else the
  placeholder metadata title, the tier-1 parser's title or its first Markdown heading, the first line of
  text, the file name. A PDF indexed before GROBID was installed gets the GROBID title only when it is
  read again (the file changes, or the index is rebuilt). :func:`read_pdf_best` resolves both helpers
  from the app settings — the entry point for other callers (e.g. parsing reference PDFs into
  ``references/parsed/``).

Every ``KbIngestError`` carries ``details["reason"]``, one of
:data:`~orange_core.kb.model.INGEST_REASONS` (``encrypted``, ``invalid_pdf``, ``not_utf8``,
``io_error``…), localized as ``kb.ingest.reason.<reason>``.

Sanitising (plan §5.17 item 7, "all ingested PDFs have hidden text removed")
--------------------------------------------------------------------------------
:func:`sanitize_text` removes characters that are invisible when the document is read but still reach
the model: zero-width characters, soft hyphens, bidirectional overrides, Unicode *tag* characters
("ASCII smuggling"), every other format (``Cf``) and control (``Cc``) character except newline and
tab, private-use code points, and every other ``Default_Ignorable_Code_Point`` (variation selectors,
the Hangul fillers U+115F/U+1160/U+3164/U+FFA0, the combining grapheme joiner U+034F, Khmer
U+17B4/U+17B5, Mongolian free variation selectors…). **This is character-level only.** Hidden text
that is drawn invisibly — white-on-white text, zero-size fonts, text placed outside the page box,
text under images — needs the page's visible glyphs. Tier 1 does not remove it either: MinerU reads
the PDF's text layer too. The review stage's visible-glyph filter (:mod:`orange_core.pdftext`) is to be
applied to knowledge-base PDFs — the built-in reader's text and tier 1's alike — when it moves there.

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

import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, Field, model_validator

from orange_core.kb.errors import KbIngestError, KbUnsupportedFile
from orange_core.kb.model import Chunk, Document, KbLayer, MediaType
from orange_core.pdftext.fonts import CidFonts, UndecodableFont, UndecodableTally

if TYPE_CHECKING:
    from orange_core.components.pdf import PdfMetadataSource, Tier1Parser
    from orange_core.config import AppConfig

__all__ = [
    "CHUNKER_VERSION",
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
    "usable_pdf_title",
]

log = logging.getLogger(__name__)

#: Bump when chunk boundaries change; a different value makes an index ``needs_rebuild``.
CHUNKER_VERSION = "md-heading-v2"
#: The version of the text :func:`read_pdf` extracts, recorded per indexed PDF. A PDF indexed by an
#: older version is read again only if this version reads it differently (:func:`pdf_text_changed`).
#: ``cid-1``: Type 0 fonts without ``/ToUnicode`` decoded through their character collection.
PDF_TEXT_VERSION = "cid-1"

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


# --- sanitising -------------------------------------------------------------------------------

_LINE_BREAKS = str.maketrans({"\r": "\n", " ": "\n", " ": "\n\n", "\x0c": "\n\n", "\x85": "\n"})
_SPACE_CONTROLS = str.maketrans({"\x0b": " ", "\x1c": " ", "\x1d": " ", "\x1e": " ", "\x1f": " "})


# Default_Ignorable_Code_Point ranges (Unicode DerivedCoreProperties) — rendered as nothing, so they
# can carry hidden data. Most are also Cf; the others (Mn, Lo, Cn) are listed here explicitly.
_DEFAULT_IGNORABLE: tuple[tuple[int, int], ...] = (
    (0x00AD, 0x00AD),  # soft hyphen
    (0x034F, 0x034F),  # combining grapheme joiner
    (0x061C, 0x061C),  # Arabic letter mark
    (0x115F, 0x1160),  # Hangul choseong / jungseong fillers
    (0x17B4, 0x17B5),  # Khmer inherent vowels
    (0x180B, 0x180F),  # Mongolian free variation selectors, vowel separator
    (0x200B, 0x200F),  # zero-width space / joiners, LRM / RLM
    (0x202A, 0x202E),  # bidi embeddings / overrides
    (0x2060, 0x206F),  # word joiner, invisible operators, bidi isolates, deprecated formats
    (0x3164, 0x3164),  # Hangul filler
    (0xFE00, 0xFE0F),  # variation selectors
    (0xFEFF, 0xFEFF),  # zero-width no-break space / BOM
    (0xFFA0, 0xFFA0),  # halfwidth Hangul filler
    (0xFFF0, 0xFFF8),  # unassigned specials
    (0x1BCA0, 0x1BCA3),  # shorthand format controls
    (0x1D173, 0x1D17A),  # musical symbol format controls
    (0xE0000, 0xE0FFF),  # tags, variation selectors supplement, reserved
)


def _is_default_ignorable(cp: int) -> bool:
    return any(lo <= cp <= hi for lo, hi in _DEFAULT_IGNORABLE)


def _is_hidden(ch: str) -> bool:
    if " " <= ch <= "~" or ch in "\n\t":  # printable ASCII fast path
        return False
    cat = unicodedata.category(ch)
    if cat in ("Cf", "Cc", "Co", "Cs"):
        return True
    return _is_default_ignorable(ord(ch))


def hidden_character_kind(ch: str) -> str | None:
    """Why :func:`sanitize_text` removes ``ch`` (``None``: it is kept): ``format`` (zero-width
    characters, bidirectional controls, Unicode tags: category ``Cf``), ``control`` (``Cc`` other than
    newline and tab), ``private_use``, ``surrogate`` or ``ignorable`` (other default-ignorable code
    points: variation selectors, Hangul fillers …). Used by the hidden-text report of the review stage."""
    if not _is_hidden(ch):
        return None
    cat = unicodedata.category(ch)
    return {"Cf": "format", "Cc": "control", "Co": "private_use", "Cs": "surrogate"}.get(cat, "ignorable")


def sanitize_text(text: str) -> str:
    """Remove invisible / control characters and normalise line breaks (see module docstring).

    Keeps ``\\n`` and ``\\t``; ``\\r\\n``/``\\r``/U+2028 become ``\\n``, U+2029 and form feeds a blank
    line; trailing spaces are dropped and runs of 3+ blank lines collapse to one blank line.
    """
    if not text:
        return ""
    text = text.replace("\r\n", "\n").translate(_LINE_BREAKS).translate(_SPACE_CONTROLS)
    text = "".join(ch for ch in text if not _is_hidden(ch))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n")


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
    pdf_reader: str | None = None
    """PDFs: the reader that produced the text (:attr:`PdfText.reader`)."""
    pdf_tier1_failed: str | None = None
    """PDFs: the tier-1 parser and installation that could not read the file (:attr:`PdfText.tier1_failed`)."""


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
    """Sanitised text of every page (line breaks folded)."""
    title: str = ""
    """The document title (module docstring, "Titles"; '' if none was found)."""
    metadata_title: str = ""
    """The title in the PDF's own document information ('' if none)."""
    undecodable: list[UndecodableFont] = field(default_factory=list)
    """Fonts whose glyphs could not be decoded, with their pages: U+FFFD stands there in ``pages`` (the
    text is incomplete)."""
    reader: str = PDF_TEXT_VERSION
    """Which reader produced :attr:`pages`: :data:`PDF_TEXT_VERSION` (the built-in pypdf reader) or a
    tier-1 parser's ``reader_id`` (``mineru-4.2.3``)."""
    tier1_failed: str | None = None
    """The tier-1 parser (its ``attempt_id``) that could not read this file (the built-in reader's text is
    used instead)."""
    tier1_unavailable: bool = False
    """Tier 1 was wanted but is unusable right now (not this file's fault; the built-in reader's text is
    used and nothing is recorded against the file)."""


def read_pdf(
    path: Path, *, tier1: Tier1Parser | None = None, metadata: PdfMetadataSource | None = None
) -> PdfText:
    """The text of every page of a PDF, its title and what could not be decoded (module docstring).

    ``tier1``: a tier-1 parser (MinerU) to try first; when it cannot read the file the built-in reader is
    used and :attr:`PdfText.tier1_failed` is set, when it is unusable altogether
    (:class:`~orange_core.components.pdf.Tier1Unavailable`) :attr:`PdfText.tier1_unavailable` is set
    instead. ``metadata``: a source of bibliographic data (GROBID) whose title is used when the PDF has no
    usable title of its own (module docstring). Raises :class:`~orange_core.kb.errors.KbIngestError`
    (``io_error``, ``encrypted``, ``invalid_pdf``) only from the built-in reader."""
    pdf: PdfText | None = None
    tier1_failed: str | None = None
    tier1_unavailable = False
    if tier1 is not None:
        try:
            pdf = _read_pdf_tier1(path, tier1)
        except Exception as exc:  # tier 1 is an optional extra: the built-in reader is always there
            from orange_core.components.pdf import Tier1Unavailable

            if isinstance(exc, Tier1Unavailable):
                log.info("%s is unavailable (%s); reading %s with the built-in reader", tier1.reader_id, exc, path)
                tier1_unavailable = True
            else:
                log.warning("%s could not read %s (%s); using the built-in reader", tier1.reader_id, path, exc)
                tier1_failed = tier1_attempt_id(tier1)
    if pdf is None:
        pdf = _read_pdf_builtin(path)
        pdf.tier1_failed = tier1_failed
        pdf.tier1_unavailable = tier1_unavailable
    if metadata is not None and not usable_pdf_title(pdf.metadata_title):
        try:
            header = metadata.header(path)
        except Exception as exc:  # the protocol says "never raises"; one bad source must not fail an ingest
            log.warning("%s could not read the metadata of %s: %s", getattr(metadata, "source_id", "?"), path, exc)
            header = None
        title = sanitize_text(header.title).strip() if header is not None and header.title else ""
        if title:
            pdf.title = title[:500]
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


def _pdf_metadata_title(path: Path) -> str:
    """The title in the PDF's document information ('' when none or unreadable)."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(path.read_bytes()))
        if reader.is_encrypted and not reader.decrypt(""):
            return ""
        meta = reader.metadata
        return sanitize_text(str(meta.title)).strip() if meta is not None and meta.title else ""
    except Exception:
        return ""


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


def _read_pdf_tier1(path: Path, tier1: Tier1Parser) -> PdfText:
    result = tier1.parse(path)
    pages = [sanitize_text(page).strip() for page in result.pages]
    if not any(pages):
        raise ValueError("the tier-1 parser found no text")
    metadata_title = _pdf_metadata_title(path)
    title = metadata_title or sanitize_text(result.title).strip() or _markdown_title(pages)
    return PdfText(pages=pages, title=title[:500], metadata_title=metadata_title, reader=tier1.reader_id)


def _read_pdf_builtin(path: Path) -> PdfText:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError as exc:  # pragma: no cover - pypdf is a declared dependency
        raise KbIngestError("pypdf is not installed", details={"path": str(path)}) from exc
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise KbIngestError(f"{path.name}: {exc}", details={"path": str(path), "reason": "io_error"}) from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise KbIngestError(
                f"{path.name} is encrypted", details={"path": str(path), "reason": "encrypted"}
            )
        # Type 0 fonts pypdf cannot decode by itself (None for most PDFs: then nothing is touched)
        fonts = CidFonts.of(reader, len(reader.pages))
        tally = UndecodableTally()
        pages = []
        for number, page in enumerate(reader.pages, start=1):
            on_page = UndecodableTally()  # counted only if the page is extracted
            try:
                if fonts is not None:
                    fonts.apply(fonts.collect(page, reader, tally=on_page, page_number=number))
                raw = page.extract_text() or ""
                tally.update(on_page)
            except Exception as exc:  # one broken page must not lose the whole document
                log.warning("pypdf could not extract a page of %s: %s", path, exc)
                raw = ""
            pages.append(_fold_pdf_lines(sanitize_text(raw)))
        title = ""
        try:
            meta = reader.metadata
            if meta is not None and meta.title:
                title = sanitize_text(str(meta.title)).strip()
        except Exception:
            title = ""
    except KbIngestError:
        raise
    except Exception as exc:
        # pypdf raises all kinds of errors on malformed files (PyPdfError, but also AttributeError,
        # RecursionError, IndexError…): any of them means "this PDF cannot be read".
        kind = "pdf" if isinstance(exc, PyPdfError) else type(exc).__name__
        raise KbIngestError(
            f"{path.name}: cannot read PDF ({kind}: {str(exc)[:200]})",
            details={"path": str(path), "reason": "invalid_pdf"},
        ) from exc
    undecodable = tally.fonts()
    if undecodable:
        log.warning(
            "%s: the text of %d glyph(s) could not be decoded (fonts: %s)",
            path,
            sum(f.glyphs for f in undecodable),
            ", ".join(sorted({f.font for f in undecodable})),
        )
    return PdfText(pages=pages, title=title, metadata_title=title, undecodable=undecodable)


#: Reader ids of the tier-1 parsers (``orange_core.components.pdf``): ``mineru-<version>``.
TIER1_READER_PREFIXES = ("mineru-",)


def is_tier1_reader(reader: str | None) -> bool:
    """Whether ``reader`` (a recorded :attr:`PdfText.reader`) names a tier-1 parser."""
    return bool(reader) and str(reader).startswith(TIER1_READER_PREFIXES)


def tier1_attempt_id(tier1: Tier1Parser) -> str:
    """What a file tier 1 cannot read records (``attempt_id``; ``reader_id`` for parsers without one)."""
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
    """Whether a PDF's metadata title is a real title: not empty and not a placeholder a program wrote
    (``Microsoft Word - draft.docx``, a file name such as ``main.tex`` or ``paper.pdf``, ``untitled``)."""
    title = title.strip()
    return bool(title) and _PLACEHOLDER_TITLE_RE.match(title) is None


def pdf_text_changed(path: Path, version: str | None) -> bool:
    """Whether :func:`read_pdf` reads the PDF ``path`` differently from the PDF text ``version`` it was
    indexed with (``None``: before :data:`PDF_TEXT_VERSION` existed, pypdf alone): it has a Type 0 font
    that needs decoding. A quick look (the fonts of the page resources, no content stream); ``False``
    when the file cannot be read (its index entry stays as it is)."""
    if version == PDF_TEXT_VERSION:
        return False
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(path.read_bytes()))
        if reader.is_encrypted and not reader.decrypt(""):
            return False
        return CidFonts.of(reader, len(reader.pages)) is not None
    except Exception as exc:
        log.debug("cannot check the fonts of %s: %s", path, exc)
        return False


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
