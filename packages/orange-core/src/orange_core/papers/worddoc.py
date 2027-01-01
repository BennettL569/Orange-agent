"""DOCX package helpers for Word export (standard library only)."""

from __future__ import annotations

import io
import posixpath
import re
import unicodedata
import zipfile
from collections.abc import Iterable
from xml.etree import ElementTree

from orange_core.papers.texscan import printed_text
from orange_core.papers.wordmacros import DEFINERS, definition_at
from orange_core.papers.wordscan import calls, commands, math_spans, read_arguments
from orange_core.papers.wordtex import WordSource
from orange_core.papers.wordunits import UNIT_COMMANDS

__all__ = [
    "build_reference_docx",
    "check_reference_docx",
    "docx_pictures",
    "docx_text",
    "missing_passages",
    "strip_reference_media",
]

MAX_REFERENCE_PACKED = 20 * 1024 * 1024
MAX_REFERENCE_UNPACKED = 100 * 1024 * 1024
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
# Latin, Chinese and Japanese (each character), Greek, Cyrillic and Korean
_TOKEN = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)*|[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]|[\u0370-\u052f\u1100-\u11ff\uac00-\ud7af]+")
_DOCTYPE = re.compile(br"<!\s*DOCTYPE", re.IGNORECASE)
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_RELATIONSHIP = re.compile(r"<(?:\w+:)?Relationship\b[^>]*?(?:/>|>\s*</(?:\w+:)?Relationship>)")
_ATTRIBUTE = re.compile(r"""\b(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_BODY_FONT = '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman" w:eastAsia="宋体"/>'
# child order of the property elements (ECMA-376): Word repairs or refuses a file that breaks it
_ORDER = {
    "rPr": "rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof "
    "snapToGrid vanish webHidden color spacing w kern position sz szCs highlight u effect bdr shd fitText "
    "vertAlign rtl cs em lang eastAsianLayout specVanish oMath",
    "pPr": "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd "
    "tabs suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi "
    "adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection "
    "textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange",
    "tblPr": "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc "
    "tblCellSpacing tblInd tblBorders shd tblLayout tblCellMar tblLook tblCaption tblDescription",
}
_ELEMENT = re.compile(r"<w:(\w+)\b[^>]*?/>|<w:(\w+)\b[^>]*>.*?</w:\2>", re.DOTALL)
_HEAD_FONT = '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman" w:eastAsia="黑体"/>'


def _style(text: str, style_id: str, patch) -> str:
    match = re.search(r'<w:style\b[^>]*\bw:styleId="' + re.escape(style_id) + r'".*?</w:style>', text, re.DOTALL)
    if match is None:
        return text
    return text[: match.start()] + patch(match[0]) + text[match.end() :]


def _run_properties(style: str) -> tuple[int, int]:
    match = re.search(r"<w:rPr\b[^>]*>", style)
    if match is not None:
        return match.end(), match.end()
    return style.find("<w:rPr"), style.find("<w:rPr")


def _font_patch(style: str, font: str) -> str:
    start, end = _run_properties(style)
    if start < 0:
        return style
    head, tail = style[:start], style[end:]
    tail = re.sub(r"<w:rFonts\b[^>]*/>", "", tail, count=1)
    return head + font + tail


def _size_patch(style: str, half_points: int) -> str:
    def replace(match: re.Match[str]) -> str:
        return f'<w:sz{match.group(1) or ""} w:val="{half_points}"/>'

    style = re.sub(r'<w:sz(Cs)?\s+w:val="\d+"\s*/>', replace, style)
    if not re.search(r"<w:sz\s", style):
        start, end = _run_properties(style)
        if start >= 0:
            style = style[:start] + f'<w:sz w:val="{half_points}"/><w:szCs w:val="{half_points}"/>' + style[end:]
    return style


def _child(style: str, tag: str) -> str:
    """``style`` with an (empty) ``w:pPr`` / ``w:rPr`` child, placed in schema order."""
    style = re.sub(rf"<w:{tag}\s*/>", f"<w:{tag}></w:{tag}>", style)
    if re.search(rf"<w:{tag}\b[^>]*>", style):
        return style
    after = ("<w:rPr", "<w:tblPr", "<w:trPr", "<w:tcPr", "<w:tblStylePr") if tag == "pPr" else (
        "<w:tblPr", "<w:trPr", "<w:tcPr", "<w:tblStylePr"
    )
    positions = [style.find(mark) for mark in (*after, "</w:style>")]
    at = min(p for p in positions if p >= 0)
    return style[:at] + f"<w:{tag}></w:{tag}>" + style[at:]


def _centred(style: str, *, upright: bool = False) -> str:
    style = _child(style, "pPr")
    style = re.sub(r"<w:jc\b[^>]*/>", "", style)
    # w:jc comes after spacing/indent and before outlineLvl; a pandoc style has nothing else after it.
    at = style.find("<w:outlineLvl")
    if at < 0:
        at = style.index("</w:pPr>")
    style = style[:at] + '<w:jc w:val="center"/>' + style[at:]
    if upright:
        style = _child(style, "rPr")
        style = re.sub(r"<w:i(?:Cs)?\b[^>]*/>", "", style)
        start, _ = _run_properties(style)
        style = style[:start] + '<w:i w:val="0"/><w:iCs w:val="0"/>' + style[start:]
    return style


def _ordered(style: str) -> str:
    """``style`` with the children of its property elements in schema order."""
    for tag, names in _ORDER.items():
        rank = {name: n for n, name in enumerate(names.split())}

        def sort(match: re.Match[str], rank: dict[str, int] = rank) -> str:
            children = sorted(
                (child for child in _ELEMENT.finditer(match[2])),
                key=lambda child: rank.get(child[1] or child[2], len(rank)),
            )
            return match[1] + "".join(child[0] for child in children) + match[3]

        style = re.sub(rf"(<w:{tag}(?:\s[^>]*)?(?<!/)>)(.*?)(</w:{tag}>)", sort, style, flags=re.DOTALL)
    return style


def _table_patch(style: str) -> str:
    borders = (
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="12" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="single" w:sz="12" w:space="0" w:color="auto"/>'
        "</w:tblBorders>"
    )
    style = re.sub(r"<w:tblPr\s*/>", "<w:tblPr></w:tblPr>", style)
    style = re.sub(r"<w:tblBorders\b.*?</w:tblBorders>", "", style, flags=re.DOTALL)
    if "</w:tblPr>" not in style:
        at = min(p for p in (style.find(m) for m in ("<w:trPr", "<w:tcPr", "<w:tblStylePr", "</w:style>")) if p >= 0)
        style = style[:at] + "<w:tblPr></w:tblPr>" + style[at:]
    style = style.replace("</w:tblPr>", borders + "</w:tblPr>", 1)
    # rows do not split over pages: a property of the style itself, after its w:tblPr
    head, mark, tail = style.partition("</w:tblPr>")
    if not tail.lstrip().startswith("<w:trPr"):
        tail = "<w:trPr><w:cantSplit/></w:trPr>" + tail
    style = head + mark + tail
    first_row = (
        '<w:tblStylePr w:type="firstRow"><w:tcPr><w:tcBorders>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="auto"/>'
        "</w:tcBorders></w:tcPr></w:tblStylePr>"
    )
    if 'w:type="firstRow"' not in style:
        style = style.replace("</w:style>", first_row + "</w:style>")
    return _ordered(style)


def _heading(style: str, size: int, bold: bool) -> str:
    style = _child(style, "rPr")
    style = re.sub(r"<w:(?:b|bCs|i|iCs|color)\b[^>]*/>" if bold else r"<w:(?:i|iCs|color)\b[^>]*/>", "", _font_patch(style, _HEAD_FONT))
    start, _ = _run_properties(style)
    style = style[:start] + ("<w:b/><w:bCs/>" if bold else "") + '<w:i w:val="0"/><w:iCs w:val="0"/><w:color w:val="000000"/>' + style[start:]
    return _size_patch(style, size)


# what pandoc writes a name of and its file has no style for: the pictures side by side, and the notes below a table
_OWN_STYLES = (
    '<w:style w:type="table" w:customStyle="1" w:styleId="FigureTable"><w:name w:val="Figure Table"/><w:semiHidden/>'
    '<w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="0" w:type="dxa"/>'
    '<w:bottom w:w="0" w:type="dxa"/><w:right w:w="0" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
    '<w:style w:type="paragraph" w:customStyle="1" w:styleId="TableNote"><w:name w:val="Table Note"/><w:basedOn w:val="BodyText"/>'
    '<w:qFormat/><w:pPr><w:spacing w:before="60" w:after="60"/></w:pPr><w:rPr><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
)


def _spaced(style: str, before: int, after: int) -> str:
    style = re.sub(r"<w:spacing\b[^>]*/>", "", _child(style, "pPr"), count=1)
    return style.replace("</w:pPr>", f'<w:spacing w:before="{before}" w:after="{after}"/></w:pPr>', 1)


def _justified(style: str) -> str:
    style = re.sub(r"<w:jc\b[^>]*/>", "", _child(style, "pPr"))
    return style.replace("</w:pPr>", '<w:jc w:val="both"/></w:pPr>', 1)


def _styles_xml(data: bytes, language: str) -> bytes:
    text, chinese = data.decode("utf-8"), language.startswith("zh")
    text = re.sub(r"<w:rFonts\b[^>]*majorEastAsia[^>]*/>", _HEAD_FONT, text)
    text = re.sub(r"<w:rFonts\b[^>]*minorEastAsia[^>]*/>", _BODY_FONT, text)
    sizes = (("Title", 36), ("Heading1", 28), ("Heading2", 24), ("Heading3", 24))
    for style_id, size in (*sizes, ("Heading4", 24), ("Heading5", 24), ("Heading6", 24)):
        bold = not chinese and style_id != "Title"  # as in the PDF; the font of Chinese headings is a bold one
        text = _style(text, style_id, lambda s, size=size, bold=bold: _ordered(_heading(s, size, bold)))
    text = _style(text, "Normal", lambda s: _font_patch(s, _BODY_FONT))
    for style_id, before, after in (("ImageCaption", 0, 240), ("TableCaption", 240, 120)):  # a table and a figure may follow each other
        text = _style(text, style_id, lambda s, before=before, after=after: _ordered(_spaced(_centred(s, upright=True), before, after)))
    for style_id in ("BodyText", "Abstract", "FootnoteText") if chinese else ():  # words are not divided: English lines would get gaps
        text = _style(text, style_id, lambda s: _ordered(_justified(s)))
    text = _style(text, "CaptionedFigure", lambda s: _ordered(_spaced(_centred(s), 180, 60)))
    text = _style(text, "Table", _table_patch)
    if 'w:styleId="FigureTable"' not in text:
        text = text.replace("</w:styles>", _OWN_STYLES + "</w:styles>")
    return text.encode("utf-8")


# A4 with margins of 2.5 cm, as in Orange's LaTeX templates: pandoc's file names no page, and Word then takes US Letter
_PAGE = (
    '<w:pgSz w:w="11906" w:h="16838"/>'
    '<w:pgMar w:top="1417" w:right="1417" w:bottom="1417" w:left="1417" w:header="709" w:footer="709" w:gutter="0"/>'
)
# without it Word opens the file in "Compatibility Mode"; the switches are those of a new file of Word 2013 and later
_COMPATIBILITY = "<w:compat>" + "".join(
    f'<w:compatSetting w:name="{name}" w:uri="http://schemas.microsoft.com/office/word" w:val="{value}"/>'
    for name, value in (
        ("compatibilityMode", 15), ("overrideTableStyleFontSizeAndJustification", 1), ("enableOpenTypeFeatures", 1),
        ("doNotFlipMirrorIndents", 1), ("differentiateMultirowTableHeaders", 1), ("useWord2013TrackBottomHyphenation", 0),
    )
) + "</w:compat>"


# the number of the page, as below each page of the PDF
_FOOTER_ID = "rIdOrangeFooter"
_FOOTER = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:ftr xmlns:w="{_W}"><w:p><w:pPr><w:jc w:val="center"/></w:pPr>'
    '<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
    '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>'
)
_FOOTER_LINKS = {
    "[Content_Types].xml": (
        "</Types>",
        '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>',
    ),
    "word/_rels/document.xml.rels": (
        "</Relationships>",
        f'<Relationship Id="{_FOOTER_ID}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>',
    ),
}


def _document_xml(data: bytes, footer: bool) -> bytes:
    """The page and its footer in the last section of the reference document."""
    text = data.decode("utf-8")
    if "<w:pgSz" in text:
        return data
    text = re.sub(r"<w:sectPr\b([^>]*?)\s*/>", r"<w:sectPr\1></w:sectPr>", text)
    if "<w:sectPr" not in text:
        text = text.replace("</w:body>", "<w:sectPr></w:sectPr></w:body>")
    # the notes come before the page in the schema
    text = re.sub(r"(<w:sectPr\b[^>]*>(?:\s*<w:(footnotePr|endnotePr)\b.*?</w:\2>)*)", lambda m: m[1] + _PAGE, text, flags=re.DOTALL)
    if footer:
        link = f'<w:footerReference xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" w:type="default" r:id="{_FOOTER_ID}"/>'
        text = re.sub(r"<w:sectPr\b[^>]*>", lambda m: m[0] + link, text)
    return text.encode("utf-8")


def _settings_xml(data: bytes) -> bytes:
    text = data.decode("utf-8")
    if "compatibilityMode" in text:
        return data
    text = re.sub(r"<w:compat\s*/>|<w:compat>.*?</w:compat>", "", text, flags=re.DOTALL)
    # the schema wants it before these
    at = min((found.start() for found in re.finditer(r"<w:(?:docVars|rsids|themeFontLang|clrSchemeMapping|shapeDefaults|decimalSymbol|listSeparator)\b|<m:mathPr\b|</w:settings>", text)), default=-1)
    return data if at < 0 else (text[:at] + _COMPATIBILITY + text[at:]).encode("utf-8")


def build_reference_docx(default: bytes, language: str) -> bytes:
    """Patch the styles, the page and the settings of pandoc's default reference document.

    Zip entry metadata (including timestamps) is retained. A style absent in another pandoc release
    is skipped; a malformed reference document raises the zip/XML error to the caller's output check.
    """
    source = zipfile.ZipFile(io.BytesIO(default))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as target:
        names = source.namelist()
        footer = names.count("word/footer1.xml") == 0 and all(name in names for name in _FOOTER_LINKS)
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "word/styles.xml":
                data = _styles_xml(data, language)
            elif info.filename == "word/document.xml":
                data = _document_xml(data, footer)
            elif info.filename == "word/settings.xml":
                data = _settings_xml(data)
            elif footer and info.filename in _FOOTER_LINKS:
                end, link = _FOOTER_LINKS[info.filename]
                data = data.replace(end.encode(), (link + end).encode())
            target.writestr(info, data)
        if footer:
            info = zipfile.ZipInfo("word/footer1.xml", source.getinfo("word/document.xml").date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(info, _FOOTER)
    return output.getvalue()


def check_reference_docx(data: bytes) -> str | None:
    """A reason code for an unusable custom reference DOCX; ``None`` when it is acceptable."""
    if len(data) > MAX_REFERENCE_PACKED:
        return "too_large"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            if any(name.casefold().endswith("vbaproject.bin") for name in names):
                return "macro"
            if "word/document.xml" not in names:
                return "missing_document"
            if "word/styles.xml" not in names:
                return "missing_styles"
            if sum(info.file_size for info in archive.infolist()) > MAX_REFERENCE_UNPACKED:
                return "too_large_unpacked"
    except (zipfile.BadZipFile, OSError):
        return "not_docx"
    return None


def _target(rels: str, element: str) -> str | None:
    """The package part an internal relationship of the ``rels`` part points to."""
    attributes = {m[1]: m[2] if m[2] is not None else m[3] for m in _ATTRIBUTE.finditer(element)}
    target = attributes.get("Target")
    if target is None or attributes.get("TargetMode") == "External":
        return None
    base = posixpath.dirname(posixpath.dirname(rels))
    path = target.lstrip("/") if target.startswith("/") else posixpath.join(base, target)
    return posixpath.normpath(path).casefold()


def strip_reference_media(data: bytes) -> bytes:
    """A reference document without the pictures that no header or footer shows.

    pandoc copies every ``word/media`` part of the reference document into its result, shown or not:
    a file Orange exported earlier would carry its paper's figures on into another paper's file.
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [(info, archive.read(info)) for info in archive.infolist()]
    relations = {info.filename: body for info, body in entries if info.filename.endswith(".rels")}
    used = {
        _target(name, element)
        for name, body in relations.items()
        if re.fullmatch(r"word/_rels/(?:header|footer)\d*\.xml\.rels", name)
        for element in _RELATIONSHIP.findall(body.decode("utf-8"))
    }
    dropped = {
        info.filename.casefold()
        for info, _ in entries
        if info.filename.casefold().startswith("word/media/") and info.filename.casefold() not in used
    }
    if not dropped:
        return data
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for info, body in entries:
            name = info.filename
            if name.casefold() in dropped:
                continue
            if name in relations:
                text = body.decode("utf-8")
                kept = _RELATIONSHIP.sub(lambda m, name=name: "" if _target(name, m[0]) in dropped else m[0], text)
                body = kept.encode("utf-8") if kept != text else body
            elif name == "[Content_Types].xml":
                text = body.decode("utf-8")
                kept = re.sub(
                    r'<Override\b[^>]*?\bPartName="/([^"]*)"[^>]*?/>',
                    lambda m: "" if m[1].casefold() in dropped else m[0],
                    text,
                )
                body = kept.encode("utf-8") if kept != text else body
            target.writestr(info, body)
    return output.getvalue()


def _xml_part(data: bytes) -> ElementTree.Element:
    if _DOCTYPE.search(data):
        raise ValueError("DOCTYPE is not allowed in a DOCX XML part")
    return ElementTree.fromstring(data)


def docx_text(data: bytes) -> list[str]:
    """Paragraph text of ``document.xml`` and ``footnotes.xml`` (tabs and breaks become spaces)."""
    paragraphs: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in ("word/document.xml", "word/footnotes.xml"):
            try:
                raw = archive.read(name)
            except KeyError:
                continue
            root = _xml_part(raw)
            for paragraph in root.iter(f"{{{_W}}}p"):
                pieces: list[str] = []
                for node in paragraph.iter():
                    if node.tag in (f"{{{_W}}}t", f"{{{_M}}}t"):
                        pieces.append(node.text or "")
                    elif node.tag in (f"{{{_W}}}tab", f"{{{_W}}}br", f"{{{_W}}}cr"):
                        pieces.append(" ")
                paragraphs.append("".join(pieces))
    return paragraphs


def docx_pictures(data: bytes) -> set[str]:
    """The file names of the pictures shown in the text and the footnotes, as pandoc records them."""
    names: set[str] = set()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for part in ("word/document.xml", "word/footnotes.xml"):
            try:
                raw = archive.read(part)
            except KeyError:
                continue
            for node in _xml_part(raw).iter(f"{{{_PIC}}}cNvPr"):
                names.add(posixpath.basename(node.get("descr") or ""))
    return names


def _mask(text: str, start: int, end: int) -> None:
    for i in range(max(0, start), min(len(text), end)):
        if text[i] not in "\r\n":
            text[i] = "|"


# what keeps a word together in LaTeX: filled with NUL, which a token may contain and then loses
_ACCENTS = re.compile(
    r"(?<!\\)(?:\\[\"'`^~=.]\s*\{?\s*|\\[cvuHrkdtb](?:\s*\{|\s+))(?:\\(?=[ij]))?([A-Za-z])\}?"
)
# letters written as commands, and the plain letter both sides are compared as (one for one)
_LETTER_COMMANDS = re.compile(r"(?<!\\)\\(AA|aa|AE|ae|OE|oe|ss|O|o|L|l|i|j)(?![A-Za-z])(?:\{\}|[ \t]*)")
_LETTERS = str.maketrans("øØłŁıȷßæÆœŒ", "oOlLijsaAoO")
_FORMATS = re.compile(
    r"\\(?:textbf|textit|emph|texttt|textsc|textrm|textsf|textsl|textup|textmd|textnormal|underline|textsubscript|textsuperscript|"
    r"textcolor(?:\[[^]]*\])?\{[^{}]*\})(?=\{)|"
    r"(?<=\{)\\(?:bfseries|mdseries|itshape|slshape|scshape|upshape|rmfamily|sffamily|ttfamily|normalfont|bf|it|sl|sc|rm|sf|tt|em)(?![A-Za-z])[ \t]*"
)
# commands Word shows only the last argument of, and commands with nothing in them that could be compared
_LAST_PRINTED = {
    "multicolumn": "mmm", "multirow": "omoom", "textcolor": "omm", "hypertarget": "mm", "href": "omm", "hyperref": "om", "footnotetext": "om",
}  # fmt: skip
_UNPRINTED = {
    "color": "om", "setcounter": "mm", "addtocounter": "mm", "documentclass": "om", "fontsize": "mm", "ding": "m", "footnotemark": "o",
    "num": "om", "ang": "om", "numlist": "om", "numrange": "omm",
} | UNIT_COMMANDS  # fmt: skip
_ENVIRONMENTS = {
    "tabular": "om", "tabular*": "mom", "tabularx": "mom", "longtable": "om", "array": "om", "minipage": "ooom",
    "subfigure": "ooom", "subfigure*": "ooom",
}  # fmt: skip
# their text stands in a paragraph of its own
_APART = dict.fromkeys(("section", "subsection", "subsubsection", "paragraph", "subparagraph", "caption", "footnote"), "*om")


def _join_words(raw: str) -> str:
    raw = _ACCENTS.sub(lambda m: "\0" * (m.start(1) - m.start()) + m[1] + "\0" * (m.end() - m.end(1)), raw)
    raw = re.sub(r"(?<!\\)\\-", "\0\0", raw)
    raw = _LETTER_COMMANDS.sub(lambda m: m[1][0].translate(_LETTERS) + "\0" * (len(m[0]) - 1), raw)
    return _FORMATS.sub(lambda m: "\0" * len(m[0]), raw)


def _fold(text: str) -> str:
    """Letters without their accents, one character for one, so that offsets stay."""

    def base(ch: str) -> str:
        if ch.isascii():
            return ch
        parts = unicodedata.normalize("NFKD", ch)
        plain = parts[0].isascii() and parts[0].isalpha() and all(map(unicodedata.combining, parts[1:]))
        return parts[0] if plain else ch

    return "".join(map(base, unicodedata.normalize("NFC", text.translate(_LETTERS))))


_Token = tuple[str, int, bool, bool]  # the word, where it starts, whether something printed touches it on either side


def _segments(tex: str) -> list[list[_Token]]:
    folded = _fold(tex)
    text = list(printed_text(folded if len(folded) == len(tex) else tex))
    for start, _, _, end in math_spans("".join(text)):
        _mask(text, start, end)
    raw = _join_words("".join(text))
    text = list(raw)
    for call in calls(raw, _LAST_PRINTED | _UNPRINTED | {"begin": "m", "end": "m"}):
        end = call.args[-1].start if call.name in _LAST_PRINTED else call.end
        if call.name == "begin":
            shape = _ENVIRONMENTS.get(call.args[0].text.strip(), "o" if raw.startswith("[", end) else "")
            found = read_arguments(raw, end, shape)
            end = found[1] if found else end
        _mask(text, call.start, end)
    for offset, _ in commands(raw, DEFINERS):
        definition = definition_at(raw, offset)
        if definition is not None:
            _mask(text, offset, definition.end)
    apart = [call.end - 1 for call in calls(raw, _APART)]  # their closing brace ends a word
    raw = re.sub(r"\\\\(?:\[[^\]]*\])?|\\(?:[A-Za-z]+\*?[ \t]*|/)", lambda m: "|" * len(m[0]), "".join(text))
    # ``{\bfseries bold}ly``: braces between two letters do not end the word; ``}{`` ends it only between two arguments of one command
    text, opened, argument = list(raw), [], False
    for at in apart:
        text[at] = "]"
    for i, ch in enumerate(raw):
        if ch == "{":
            before = raw[i - 1 : i]
            opened.append(before in ("|", "]") or (before == "}" and argument))
            if before == "}" and argument:
                text[i] = "]"
        elif ch == "}" and opened:
            argument = opened.pop()
    raw = "".join(text)
    raw = re.sub(r"(?<=[A-Za-z\0])[{}\0]+(?=[A-Za-z])", lambda m: "\0" * len(m[0]), raw)
    out: list[list[_Token]] = []
    current: list[_Token] = []
    braces = re.compile(r"[{}\0]*(.)", re.S)
    pattern = _TOKEN.pattern.replace("[A-Za-z]+", "[A-Za-z][A-Za-z\0]*") + r"|[|&{}\]]|\n"
    for match in re.finditer(pattern, raw):
        token = match.group(0)
        if token[0] in "|&{}]\n":
            if current:
                out.append(current)
                current = []
            continue
        normalized = unicodedata.normalize("NFKC", token.replace("\0", "")).casefold()
        if normalized.isascii() and normalized.isalpha() and len(normalized) <= 2:
            if current:
                out.append(current)
                current = []
            continue
        ends = braces.match(raw[max(0, match.start() - 50) : match.start()][::-1]), braces.match(raw, match.end())
        touched = [end is not None and (end[1] in "|]\\" or end[1].isalnum()) for end in ends]
        current.append((normalized, match.start(), *touched))
    if current:
        out.append(current)
    return out


def _doc_ngrams(paragraphs: Iterable[str]) -> set[tuple[str, ...]]:
    grams: set[tuple[str, ...]] = set()
    for paragraph in paragraphs:
        tokens = [unicodedata.normalize("NFKC", m.group(0)).casefold() for m in _TOKEN.finditer(_fold(paragraph))]
        for n in (1, 2, 3):
            for i in range(len(tokens) - n + 1):
                grams.add(tuple(tokens[i : i + n]))
    return grams


def _is_there(passage: list[_Token], text: str) -> bool:
    """Whether the words stand in ``text`` one after the other. ``$k$NN`` is one word in Word: at an end that
    touches a formula or a command the word may go on."""

    def edge(word: str, touched: bool, look: str) -> str:
        kind = "0-9" if word[0].isdigit() else "a-z" if word.isascii() else ""
        return f"({look}[{kind}])" if kind and not touched else ""

    first, last = passage[0], passage[-1]
    words = r"(?:[^\w\n]|_)*".join(re.escape(token[0]) for token in passage)
    return re.search(edge(first[0], first[2], "?<!") + words + edge(last[0], last[3], "?!"), text) is not None


def missing_passages(source: WordSource, paragraphs: Iterable[str], skipped: Iterable[tuple[int, str]] = ()) -> list[tuple[int, str]]:
    """Source token passages absent from every DOCX paragraph, as ``(flat_line, text)`` pairs. ``skipped``: the
    commands pandoc named as skipped, with their line; what stands in them is known to be missing."""
    paragraphs = list(paragraphs)
    grams = _doc_ngrams(paragraphs)
    text = unicodedata.normalize("NFKC", _fold("\n".join(paragraphs))).casefold()
    tex = _without(unicodedata.normalize("NFC", source.tex), skipped)
    missing: list[tuple[int, str]] = []
    for segment in _segments(tex):
        if not segment:
            continue
        n = min(3, len(segment))
        words = [token[0] for token in segment]
        absent = [
            i for i in range(len(words) - n + 1)
            if tuple(words[i : i + n]) not in grams and not _is_there(segment[i : i + n], text)
        ]
        if not absent:
            continue
        groups: list[tuple[int, int]] = []
        start = previous = absent[0]
        for index in absent[1:]:
            if index > previous + 1:
                groups.append((start, previous))
                start = index
            previous = index
        groups.append((start, previous))
        for first, last in groups:
            line = tex.count("\n", 0, segment[first][1])
            missing.append((line, " ".join(words[first : last + n])))
    return missing


def _without(tex: str, skipped: Iterable[tuple[int, str]]) -> str:
    """``tex`` with ``|`` in place of the ``skipped`` commands, as far as they are found where they are said to stand."""
    lines = [0, *(m.end() for m in re.finditer("\n", tex))]
    text = list(tex)
    for line, words in skipped:
        words = unicodedata.normalize("NFC", words)
        if words.strip() and 0 < line <= len(lines):
            at = tex.find(words, lines[line - 1])
            if 0 <= at < (lines[line] if line < len(lines) else len(tex) + 1):
                _mask(text, at, at + len(words))
    return "".join(text)
