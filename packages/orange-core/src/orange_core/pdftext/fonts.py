"""The text of Type 0 (CID-keyed) PDF fonts that pypdf cannot decode by itself — used by the visible
text of a PDF (:mod:`orange_core.pdftext.visible`), which serves the review stage and knowledge-base
ingestion (:mod:`orange_core.kb.ingest`); ``docs/dev/WRITING.md`` part 3 §2.

**CID-keyed fonts without ``/ToUnicode``** (XeLaTeX + ctex with the Fandol fonts writes Adobe-GB1-5
fonts with ``Identity-H`` and no ``/ToUnicode``): readers find their text through the character
collection's mapping (Adobe's ``Adobe-<Ordering>-UCS2``), pypdf does not. Before pypdf extracts a page,
:meth:`CidFonts.apply` gives every Type 0 font with an ``Identity-H`` / ``Identity-V`` encoding, no
usable ``/ToUnicode`` of its own and the collection Adobe-GB1, -CNS1, -Japan1, -Korea1 or -KR an
in-memory ``/ToUnicode`` with the text of the CIDs the page shows (:mod:`orange_core.pdftext.cidmaps`),
as poppler and Acrobat read it. A font's own ``/ToUnicode`` (a CMap stream with mappings, or
``/Identity-H``) is never replaced, and a font whose codes pypdf decodes itself (a predefined CMap it
knows, ``-UCS2-`` / ``-UTF16-`` CMaps, the ``Adobe-UCS`` collection) is left alone
(:func:`font_decoding`). What still cannot be decoded — a Type 0 font without ``/ToUnicode`` in another
collection (``Adobe-Identity``: CIDs are glyph numbers) or with an encoding pypdf does not read, and CIDs
the collection's table has no text for — is shown as U+FFFD (never the code points pypdf would guess,
which can look like letters or digits) and reported (:class:`UndecodableFont`): the text is incomplete
there. pypdf decodes the string of a Type 0 font as UTF-16 before it looks the codes up, so a code
0xD800–0xDBFF directly followed by one 0xDC00–0xDFFF (glyph numbers of a large ``Adobe-Identity`` font
reach them) would be one character beyond the BMP that no two-byte entry maps: the in-memory map also
maps every such pair the page shows (:func:`surrogate_pairs`).

The map of a page holds the codes the page shows (:class:`ShownCodes`), so that pypdf, which reads the
``/ToUnicode`` of every font of a page anew, parses only those. The caller records them: the visible
text while it interprets the page; a caller that only extracts (the knowledge base) lets
:meth:`CidFonts.collect` walk the page as pypdf's ``extract_text`` reads it. A document without such a
font is never touched (:meth:`CidFonts.of` returns ``None``): its text is pypdf's, byte for byte.

Known limits: a Type 0 font is read as two bytes per code; a font's own ``/ToUnicode`` is used as it is
(codes it does not map are not completed from the collection, as poppler would; two adjacent codes pypdf
reads as one character show pypdf's guess); a simple font (Type 1, TrueType, Type 3) is decoded by pypdf
alone.
"""

from __future__ import annotations

import itertools
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from orange_core.pdftext.cidmaps import cid_map, collection_of
from orange_core.pdftext.objects import deref, get, is_string, num, string_bytes

__all__ = [
    "IDENTITY_CMAPS",
    "PYPDF_CMAPS",
    "REPLACEMENT",
    "UNDECODABLE_REASONS",
    "CidFonts",
    "FontDecoding",
    "ShownCodes",
    "UndecodableFont",
    "UndecodableTally",
    "font_decoding",
    "fonts_of",
    "has_own_to_unicode",
    "is_high",
    "is_low",
    "surrogate_pairs",
    "to_unicode_stream",
]

log = logging.getLogger(__name__)

#: Why the text of a font's glyphs is unknown (:class:`UndecodableFont`): a Type 0 font without
#: ``/ToUnicode`` in a character collection Orange has no table for (``Adobe-Identity``: the CIDs are
#: glyph numbers), with an encoding pypdf does not read (an embedded CMap, a predefined CMap it does not
#: know), or CIDs the collection's table has no text for.
UNDECODABLE_REASONS: tuple[str, ...] = ("unknown_collection", "unsupported_encoding", "unmapped_cid")
#: Predefined CMaps (ISO 32000-2 Table 116) whose codes pypdf decodes itself with a codec — the names of
#: pypdf's own table (``pypdf._cmap._predefined_cmap``; a test keeps the two in step) other than the
#: ``Identity`` ones. Every ``-UCS2-`` / ``-UTF16-`` CMap is decodable too: its codes are UTF-16.
PYPDF_CMAPS = frozenset({
    "/GB-EUC-H", "/GB-EUC-V", "/GBpc-EUC-H", "/GBpc-EUC-V", "/GBK-EUC-H", "/GBK-EUC-V", "/GBK2K-H", "/GBK2K-V",
    "/ETen-B5-H", "/ETen-B5-V", "/ETenms-B5-H", "/ETenms-B5-V", "/90ms-RKSJ-H", "/90ms-RKSJ-V",
    "/UniCNS-UTF16-H", "/UniCNS-UTF16-V", "/UniGB-UTF16-H", "/UniGB-UTF16-V", "/UniJIS-UTF16-H",
    "/UniJIS-UTF16-V",
})  # fmt: skip
IDENTITY_CMAPS = ("/Identity-H", "/Identity-V")
REPLACEMENT = "�"
_TEXT_SHOW = (b"Tj", b"TJ", b"'", b'"')
#: The operators that can add text: pypdf parses a content stream for its text only when it holds one.
_TEXT_OPERATOR = re.compile(rb"Tj|TJ|Do|['\"]")
#: Forms nested deeper than this are not walked by :meth:`CidFonts.collect` (pypdf itself only stops at
#: a cycle or at its limit of form invocations).
_MAX_FORM_DEPTH = 64


class UndecodableFont(BaseModel):
    """Glyphs of one font whose text Orange could not decode (U+FFFD in the extracted text)."""

    font: str
    """The font's ``/BaseFont`` without its subset tag."""
    reason: str
    """One of :data:`UNDECODABLE_REASONS`."""
    collection: str = ""
    """``Registry-Ordering-Supplement`` of the font's ``/CIDSystemInfo`` (empty when it has none)."""
    encoding: str = ""
    """The font's ``/Encoding`` (a CMap name, or ``embedded CMap``)."""
    glyphs: int = 0
    """Glyphs of the extracted text in this font that could not be decoded."""
    pages: list[int] = Field(default_factory=list)
    """1-based pages that show them."""


def is_high(code: int) -> bool:
    return 0xD800 <= code <= 0xDBFF


def is_low(code: int) -> bool:
    return 0xDC00 <= code <= 0xDFFF


def surrogate_pairs(codes: list[int]) -> set[tuple[int, int]]:
    """The adjacent two-byte codes of one string that pypdf reads as one character: it decodes the
    string of a Type 0 font as UTF-16-BE before it looks its characters up in the ``/ToUnicode``, so a
    code 0xD800–0xDBFF directly followed by a code 0xDC00–0xDFFF becomes one character beyond the BMP,
    which no two-byte entry maps (pypdf would keep it: its guess, possibly a digit such as U+1D7D7).
    Greedy from the left, as the decoder: a low code has one predecessor, so the pairs never overlap."""
    return {(a, b) for a, b in itertools.pairwise(codes) if is_high(a) and is_low(b)}


@dataclass(frozen=True)
class FontDecoding:
    """How the text of a Type 0 font's glyphs is found where pypdf alone would get it wrong
    (:func:`font_decoding`)."""

    font: str
    """``/BaseFont`` without its subset tag (the report)."""
    collection: str = ""
    """Orange gives the font a ``/ToUnicode`` from this collection's table (:func:`cid_map`)."""
    reason: str = ""
    """Not decodable at all (:data:`UNDECODABLE_REASONS`): every glyph is U+FFFD."""
    system: str = ""
    """``Registry-Ordering-Supplement`` as the font gives it."""
    encoding: str = ""


def _text_value(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("latin-1")
    return str(value) if value is not None else ""


def has_own_to_unicode(font_dict: Any) -> bool:
    """Whether the font has a ``/ToUnicode`` pypdf uses: a CMap stream with mappings, or an ``/Identity…``
    name (its codes are Unicode). Such a mapping is never replaced."""
    raw = get(font_dict, "/ToUnicode")
    if raw is None:
        return False
    if isinstance(raw, str):
        return str(raw).startswith("/Identity")
    try:
        data = raw.get_data()
    except Exception:
        return False
    return isinstance(data, bytes) and (b"beginbfchar" in data or b"beginbfrange" in data)


def font_decoding(font_dict: Any) -> FontDecoding | None:
    """What Orange does for the text of a font (module docstring). ``None``: nothing — not a Type 0
    font, or pypdf finds the text itself (the font's own ``/ToUnicode``, an encoding pypdf decodes, the
    ``Adobe-UCS`` collection, whose CIDs are Unicode)."""
    if (
        font_dict is None
        or str(get(font_dict, "/Subtype") or "") != "/Type0"
        or has_own_to_unicode(font_dict)
    ):
        return None
    try:
        return _decoding_of(font_dict)
    except Exception as exc:  # a font Orange cannot analyse: pypdf reads it as it is
        log.debug("font not analysed: %s", exc)
        return None


def _decoding_of(font_dict: Any) -> FontDecoding | None:
    name = str(get(font_dict, "/BaseFont") or "").removeprefix("/")
    name = (name[7:] if re.match(r"[A-Z]{6}\+", name) else name)[:120] or "?"
    descendants = get(font_dict, "/DescendantFonts")
    desc = deref(descendants[0]) if isinstance(descendants, list) and descendants else None
    info = get(desc, "/CIDSystemInfo")
    registry, ordering = _text_value(get(info, "/Registry")), _text_value(get(info, "/Ordering"))
    system = f"{registry}-{ordering}-{int(num(get(info, '/Supplement'), 0))}" if registry or ordering else ""
    raw = get(font_dict, "/Encoding")
    named = isinstance(raw, str)
    encoding = str(raw).removeprefix("/") if named else ("embedded CMap" if raw is not None else "")
    if named and str(raw) in IDENTITY_CMAPS:
        if (registry, ordering) == ("Adobe", "UCS"):
            return None
        collection = collection_of(registry, ordering)
        if collection is not None and cid_map(collection) is not None:
            return FontDecoding(name, collection=collection, system=system, encoding=encoding)
        return FontDecoding(name, reason="unknown_collection", system=system, encoding=encoding)
    if named and (str(raw) in PYPDF_CMAPS or "-UCS2-" in str(raw) or "-UTF16-" in str(raw)):
        return None
    return FontDecoding(name, reason="unsupported_encoding", system=system, encoding=encoding)


@dataclass
class ShownCodes:
    """The codes one page shows (the forms it paints included) in the fonts of :func:`font_decoding`."""

    cids: dict[str, set[int]] = field(default_factory=dict)
    """Per collection, and under ``""`` those of fonts Orange cannot decode."""
    pairs: dict[str, set[tuple[int, int]]] = field(default_factory=dict)
    """The same per key: the pairs of codes pypdf reads as one character (:func:`surrogate_pairs`)."""

    def __bool__(self) -> bool:
        return bool(self.cids)

    def add(self, decoding: FontDecoding | None, codes: list[int]) -> list[bool] | None:
        """Record the codes of one string of a font Orange decodes (or cannot decode); per glyph whether
        its text stays unknown (``None``: every glyph decodes)."""
        if decoding is None or not codes:
            return None
        key = decoding.collection  # "" for the fonts Orange cannot decode
        self.cids.setdefault(key, set()).update(codes)
        pairs = surrogate_pairs(codes)
        if pairs:
            self.pairs.setdefault(key, set()).update(pairs)
        if key:
            table = cid_map(key)
            flags = [table is None or (table.get(code) or REPLACEMENT) == REPLACEMENT for code in codes]
            return flags if any(flags) else None
        return [True] * len(codes)


@dataclass
class UndecodableTally:
    """Glyphs whose text stays unknown, per font and reason, and the pages that show them."""

    _acc: dict[tuple[str, str], tuple[FontDecoding, list[int], set[int]]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self._acc)

    def add(self, decoding: FontDecoding, glyphs: int, page: int) -> None:
        """Count ``glyphs`` undecodable glyphs of ``decoding``'s font on the 1-based ``page``."""
        if glyphs <= 0:
            return
        why = decoding.reason or "unmapped_cid"
        slot = self._acc.setdefault((decoding.font, why), (decoding, [0], set()))
        slot[1][0] += glyphs
        slot[2].add(page)

    def update(self, other: UndecodableTally) -> None:
        """Add the counts of ``other``."""
        for key, (decoding, glyphs, pages) in other._acc.items():
            slot = self._acc.setdefault(key, (decoding, [0], set()))
            slot[1][0] += glyphs[0]
            slot[2].update(pages)

    def fonts(self) -> list[UndecodableFont]:
        """The report, by font and reason."""
        return [
            UndecodableFont(font=font, reason=why, collection=d.system, encoding=d.encoding, glyphs=n[0],
                            pages=sorted(pages))
            for (font, why), (d, n, pages) in sorted(self._acc.items())
        ]  # fmt: skip


def _resources(obj: Any) -> Any:
    """The ``/Resources`` of a page or form as pypdf's ``extract_text`` looks them up (through the
    ``/Parent`` chain; ``PdfReader`` copies inherited page resources into each page already)."""
    try:
        return deref(obj.get_inherited("/Resources", None))
    except Exception:
        return None


def _resource_fonts(todo: list[Any]) -> Iterator[Any]:
    """Every font dictionary of the resources in ``todo`` and of the forms they paint, once: the
    ``/Font`` and ExtGState ``/Font`` entries."""
    seen: set[int] = set()
    alive: list[Any] = []  # keeps what was walked alive, so the ids stay unique
    while todo:
        resources = todo.pop()
        if resources is None or not hasattr(resources, "keys") or id(resources) in seen:
            continue
        seen.add(id(resources))
        alive.append(resources)
        found: list[Any] = []
        fonts = get(resources, "/Font")
        for name in list(fonts.keys()) if hasattr(fonts, "keys") else []:
            found.append(get(fonts, name))
        states = get(resources, "/ExtGState")
        for name in list(states.keys()) if hasattr(states, "keys") else []:
            entry = get(get(states, name), "/Font")
            if isinstance(entry, list) and entry:
                found.append(deref(entry[0]))
        for font in found:
            if font is not None and hasattr(font, "keys") and id(font) not in seen:
                seen.add(id(font))
                alive.append(font)
                yield font
        xobjects = get(resources, "/XObject")
        for name in list(xobjects.keys()) if hasattr(xobjects, "keys") else []:
            obj = get(xobjects, name)
            if str(get(obj, "/Subtype") or "") == "/Form":
                todo.append(get(obj, "/Resources"))


def fonts_of(reader: Any, pages: int) -> Iterator[Any]:
    """Every font dictionary the first ``pages`` pages can show text in, once: the ``/Font`` and
    ExtGState ``/Font`` entries of the pages' resources and of the forms they paint."""
    return _resource_fonts([get(page, "/Resources") for i, page in enumerate(reader.pages) if i < pages])


def to_unicode_stream(entries: list[tuple[bytes, str]]) -> Any:
    """A ToUnicode CMap with ``entries`` (source bytes → text) as ``bfchar`` lines: two-byte codes, and the
    four bytes of a pair of codes pypdf reads as one character (:func:`surrogate_pairs`; pypdf keys its
    map by the UTF-16 decoding of each source, so such an entry is found, and it is only ever read in
    memory, by pypdf)."""
    from pypdf.generic import DecodedStreamObject

    lines = [b"/CIDInit /ProcSet findresource begin", b"12 dict begin", b"begincmap",
             b"/CMapName /Orange-CID-UCS2 def", b"/CMapType 2 def", b"1 begincodespacerange", b"<0000> <FFFF>",
             b"endcodespacerange"]  # fmt: skip
    for start in range(0, len(entries), 100):
        chunk = entries[start : start + 100]
        lines.append(b"%d beginbfchar" % len(chunk))
        lines += [b"<%s> <%s>" % (source.hex().upper().encode(),
                                  text.encode("utf-16-be", "surrogatepass").hex().upper().encode())
                  for source, text in chunk]  # fmt: skip
        lines.append(b"endbfchar")
    lines += [b"endcmap", b"CMapName currentdict /CMap defineresource pop", b"end", b"end"]
    stream = DecodedStreamObject()
    stream.set_data(b"\n".join(lines) + b"\n")
    return stream


def _operations(stream: Any, reader: Any) -> list[tuple[Any, bytes]] | None:
    """The operations of a content stream as pypdf's ``extract_text`` parses them (``None``: no operator
    that can add text, so pypdf does not read it)."""
    from pypdf.generic import ContentStream

    content = stream if isinstance(stream, ContentStream) else ContentStream(stream, reader, "bytes")
    if not _TEXT_OPERATOR.search(content.get_data()):
        return None
    return list(content.operations)


def _shown_strings(operands: Any) -> Iterator[bytes]:
    """The bytes of every string operand of a text-showing operator (those of a ``TJ`` array too)."""
    for item in operands if isinstance(operands, list) else []:
        for value in item if isinstance(item, list) else [item]:
            if is_string(value):
                yield string_bytes(value)


class CidFonts:
    """The fonts of one document that need an in-memory ``/ToUnicode`` (:func:`font_decoding`, decided
    once, before anything changes) and their own ``/ToUnicode`` entries."""

    def __init__(self, fonts: list[tuple[Any, FontDecoding, Any]]) -> None:
        self._fonts = fonts
        self._by_id = {id(font): decoding for font, decoding, _original in fonts}

    @classmethod
    def of(cls, reader: Any, pages: int) -> CidFonts | None:
        """The fonts of the first ``pages`` pages that need decoding (``None``: there are none, the
        document is left as it is)."""
        fonts: list[tuple[Any, FontDecoding, Any]] = []
        for font in fonts_of(reader, pages):
            decoding = font_decoding(font)
            if decoding is not None and hasattr(font, "raw_get"):
                fonts.append((font, decoding, font.raw_get("/ToUnicode") if "/ToUnicode" in font else None))
        return cls(fonts) if fonts else None

    def apply(self, codes: ShownCodes) -> None:
        """Prepare the fonts for pypdf to extract a page that shows ``codes``: a font of a known
        collection gets the text of its CIDs (U+FFFD where the table has none), a font Orange cannot
        decode U+FFFD for every code — never the code points pypdf would guess; each pair of codes pypdf
        would read as one character the text of both codes. A font the page shows nothing of gets its own
        entry back; a font's own ``/ToUnicode`` is never replaced (:func:`has_own_to_unicode`)."""
        from pypdf.generic import NameObject

        streams: dict[str, Any] = {}
        for font, decoding, original in self._fonts:
            key = decoding.collection  # "" for the fonts Orange cannot decode
            shown = codes.cids.get(key)
            try:
                if shown:
                    if key not in streams:
                        table = cid_map(key) if key else None

                        def text(code: int, table: Any = table) -> str:
                            return (table.get(code) if table is not None else None) or REPLACEMENT

                        entries = [(code.to_bytes(2, "big"), text(code)) for code in sorted(shown)]
                        entries += [(a.to_bytes(2, "big") + b.to_bytes(2, "big"), text(a) + text(b))
                                    for a, b in sorted(codes.pairs.get(key, ()))]  # fmt: skip
                        streams[key] = to_unicode_stream(entries)
                    font[NameObject("/ToUnicode")] = streams[key]
                elif original is not None:
                    font[NameObject("/ToUnicode")] = original
                else:
                    font.pop("/ToUnicode", None)
            except Exception as exc:  # a font dictionary pypdf will not change: pypdf reads it as it is
                log.debug("no /ToUnicode for %s: %s", decoding.font, exc)

    def collect(
        self, page: Any, reader: Any = None, *, tally: UndecodableTally | None = None, page_number: int = 0
    ) -> ShownCodes:
        """The codes ``page`` shows in these fonts, found as pypdf's ``extract_text`` reads the page: its
        content stream with its resources, the form XObjects it paints (any XObject but an image, with
        the form's own resources), the font ``Tf`` names (saved by ``q``, restored by ``Q``) and every
        string operand of ``Tj``, ``TJ``, ``'`` and ``"`` (ExtGState fonts are not read, by pypdf
        either). ``tally`` counts the glyphs whose text stays unknown under ``page_number`` (a form
        painted twice counts twice). A form whose stream cannot be parsed is skipped, as pypdf skips it;
        the page's own content stream is parsed with pypdf's parser, which raises what ``extract_text``
        would raise."""
        codes = ShownCodes()
        resources = _resources(page)
        if resources is None or not any(id(font) in self._by_id for font in _resource_fonts([resources])):
            return codes  # the page shows none of these fonts
        try:
            contents = page["/Contents"].get_object()
        except (AttributeError, KeyError):  # no content: no text
            return codes
        ops = _operations(contents, reader)
        if ops is None:
            return codes
        found = self._walk(ops, resources, codes, reader, {}, set(), 0)
        if tally is not None:
            for decoding, glyphs in found:
                tally.add(decoding, glyphs, page_number)
        return codes

    def _walk(
        self, ops: list[tuple[Any, bytes]], resources: Any, codes: ShownCodes, reader: Any,
        forms: dict[int, list[tuple[FontDecoding, int]]], path: set[int], depth: int,
    ) -> list[tuple[FontDecoding, int]]:  # fmt: skip
        """Record the codes ``ops`` show; per string of an undecodable glyph its font and their count."""
        found: list[tuple[FontDecoding, int]] = []
        fonts = get(resources, "/Font")
        font: FontDecoding | None = None
        saved: list[FontDecoding | None] = []
        for operands, operator in ops:
            if operator == b"Tf":
                font = self._by_id.get(id(get(fonts, str(operands[0])))) if operands else None
            elif operator == b"q":
                saved.append(font)
            elif operator == b"Q":
                if saved:
                    font = saved.pop()
            elif operator in _TEXT_SHOW:
                if font is None:
                    continue
                for data in _shown_strings(operands):
                    flags = codes.add(
                        font, [int.from_bytes(data[i : i + 2], "big") for i in range(0, len(data) - 1, 2)]
                    )
                    if flags:
                        found.append((font, sum(flags)))
            elif operator == b"Do" and operands:
                found += self._form(operands[0], resources, codes, reader, forms, path, depth)
        return found

    def _form(
        self, name: Any, resources: Any, codes: ShownCodes, reader: Any,
        forms: dict[int, list[tuple[FontDecoding, int]]], path: set[int], depth: int,
    ) -> list[tuple[FontDecoding, int]]:  # fmt: skip
        form = get(get(resources, "/XObject"), str(name))
        if form is None or not hasattr(form, "keys") or str(get(form, "/Subtype") or "") == "/Image":
            return []
        key = id(form)
        if key in forms:  # painted before on this page: its codes are recorded already
            return forms[key]
        if key in path or depth >= _MAX_FORM_DEPTH:
            return []
        found: list[tuple[FontDecoding, int]] = []
        path.add(key)
        try:
            inner = _resources(form)
            ops = _operations(form, reader) if inner is not None else None
            if ops is not None:
                found = self._walk(ops, inner, codes, reader, forms, path, depth + 1)
        except Exception as exc:  # pypdf skips a form it cannot read too
            log.debug("form %s not read: %s", name, exc)
        finally:
            path.discard(key)
        forms[key] = found
        return found
