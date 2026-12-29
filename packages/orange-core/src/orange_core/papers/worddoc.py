"""DOCX package helpers for Word export (standard library only)."""

from __future__ import annotations

import io
import posixpath
import re
import unicodedata
import zipfile
from collections.abc import Iterable
from xml.etree import ElementTree

from orange_core.papers.texscan import control_words, printed_text, read_group, skip_space
from orange_core.papers.wordtex import WordSource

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
_TOKEN = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)*|[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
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


def _heading(style: str, size: int) -> str:
    style = _child(style, "rPr")
    style = re.sub(r"<w:(?:i|iCs|color)\b[^>]*/>", "", _font_patch(style, _HEAD_FONT))
    start, _ = _run_properties(style)
    style = style[:start] + '<w:i w:val="0"/><w:iCs w:val="0"/><w:color w:val="000000"/>' + style[start:]
    return _size_patch(style, size)


def _styles_xml(data: bytes, language: str) -> bytes:
    text = data.decode("utf-8")
    text = re.sub(r"<w:rFonts\b[^>]*majorEastAsia[^>]*/>", _HEAD_FONT, text)
    text = re.sub(r"<w:rFonts\b[^>]*minorEastAsia[^>]*/>", _BODY_FONT, text)
    sizes = (("Title", 36), ("Heading1", 28), ("Heading2", 24), ("Heading3", 24))
    for style_id, size in (*sizes, ("Heading4", 24), ("Heading5", 24), ("Heading6", 24)):
        text = _style(text, style_id, lambda s, size=size: _ordered(_heading(s, size)))
    text = _style(text, "Normal", lambda s: _font_patch(s, _BODY_FONT))
    for style_id in ("ImageCaption", "TableCaption"):
        text = _style(text, style_id, lambda s: _ordered(_centred(s, upright=True)))
    text = _style(text, "CaptionedFigure", lambda s: _ordered(_centred(s)))
    text = _style(text, "Table", _table_patch)
    return text.encode("utf-8")


def build_reference_docx(default: bytes, language: str) -> bytes:
    """Patch only ``word/styles.xml`` of pandoc's default reference document.

    Zip entry metadata (including timestamps) is retained. A style absent in another pandoc release
    is skipped; a malformed reference document raises the zip/XML error to the caller's output check.
    """
    source = zipfile.ZipFile(io.BytesIO(default))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "word/styles.xml":
                data = _styles_xml(data, language)
            target.writestr(info, data)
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


def _closer(raw: str, i: int, marker: str) -> int:
    """End of the formula closed by ``marker`` at or after ``i`` (control symbols are pairs)."""
    while i < len(raw):
        if raw.startswith(marker, i):
            return i + len(marker)
        i += 2 if raw[i] == "\\" else 1
    return len(raw)


def _mask_math(text: list[str]) -> None:
    raw = "".join(text)
    stack: list[tuple[str, int]] = []
    spans: list[tuple[int, int]] = []
    for offset, name in control_words(raw):
        if name not in ("begin", "end"):
            continue
        i = skip_space(raw, offset + 1 + len(name))
        group = read_group(raw, i)
        if group is None:
            continue
        env = group[0].strip()
        base = env.removesuffix("*")
        if base not in ("equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray", "math", "displaymath"):
            continue
        if name == "begin":
            stack.append((env, offset))
        else:
            found = next((n for n in range(len(stack) - 1, -1, -1) if stack[n][0] == env), None)
            if found is not None:
                _, start = stack.pop(found)
                spans.append((start, group[1]))
    for start, end in spans:
        _mask(text, start, end)
    raw = "".join(text)
    i = 0
    while i < len(raw):
        if raw[i] == "\\":
            marker = {"[": "\\]", "(": "\\)"}.get(raw[i + 1 : i + 2])
            if marker is None:
                i += 2  # \\, \$, \% ...: never the start of a formula
                continue
            start = i + 2
        elif raw[i] == "$":
            marker = "$$" if raw.startswith("$$", i) else "$"
            start = i + len(marker)
        else:
            i += 1
            continue
        end = _closer(raw, start, marker)
        _mask(text, i, end)
        i = end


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
_GLUE_LENGTH = re.compile(
    r"[+-]?\s*[\d.]+\s*[a-z]{2}(?![A-Za-z])(?:\s*(?:plus|minus)\s*[\d.]+\s*(?:fil{1,3}|[a-z]{2})(?![A-Za-z]))*"
)
# layout commands and how many brace arguments of theirs print nothing
_LAYOUT_ARGUMENTS = {
    "specialrule": 3,
    "addlinespace": 0,
    "rowcolor": 1,
    "cellcolor": 1,
    "columncolor": 1,
    "arrayrulecolor": 1,
    "rowcolors": 3,
    "color": 1,
}
# commands whose arguments are lengths, definitions or numbers that Word shows differently
_UNPRINTED = {
    "setlength": 2,
    "addtolength": 2,
    "newlength": 1,
    "vspace": 1,
    "hspace": 1,
    "DeclareMathOperator": 2,
    "newcommand": 2,
    "renewcommand": 2,
    "providecommand": 2,
    "DeclareRobustCommand": 2,
    "parbox": 1,
    "num": 1,
    "ang": 1,
    "numlist": 1,
    "numrange": 2,
    "si": 1,
    "unit": 1,
    "SI": 2,
    "qty": 2,
    "SIlist": 2,
    "qtylist": 2,
    "SIrange": 3,
    "qtyrange": 3,
}


def _arguments_end(raw: str, i: int, count: int) -> int:
    """The end of ``count`` arguments (braces or a command name) and the optional ones among them."""
    end = i + 1 if raw.startswith("*", i) else i
    for _ in range(count):
        at = skip_space(raw, end)
        while (optional := read_group(raw, at, "[") if raw.startswith("[", at) else None) is not None:
            at = skip_space(raw, optional[1])
        group = read_group(raw, at)
        command = re.compile(r"\\[A-Za-z]+").match(raw, at)
        if group is None and command is None:
            break
        end = group[1] if group is not None else command.end()
    return end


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


def _segments(tex: str) -> list[list[tuple[str, int]]]:
    folded = _fold(tex)
    text = list(printed_text(folded if len(folded) == len(tex) else tex))
    _mask_math(text)
    raw = _join_words("".join(text))
    text = list(raw)
    ops: list[tuple[int, int]] = []
    headings: list[int] = []  # their closing brace ends a word
    for offset, name in control_words(raw):
        i = skip_space(raw, offset + 1 + len(name))
        if name in ("begin", "end"):
            group = read_group(raw, i)
            if group is not None:
                end = group[1]
                env = group[0].strip()
                if name == "begin" and env in ("tabular", "tabular*", "tabularx", "longtable", "array"):
                    j = skip_space(raw, end)
                    if env in ("tabular*", "tabularx"):
                        width = read_group(raw, j)
                        j = skip_space(raw, width[1]) if width else j
                    optional = read_group(raw, j, "[") if j < len(raw) and raw[j] == "[" else None
                    j = skip_space(raw, optional[1]) if optional else j
                    spec = read_group(raw, j)
                    end = spec[1] if spec else end
                optional = read_group(raw, end, "[") if end < len(raw) and raw[end] == "[" else None
                if optional is not None:
                    end = optional[1]
                if name == "begin" and env in ("minipage", "subfigure", "subfigure*", "subtable", "subtable*"):
                    end = _arguments_end(raw, end, 1)  # the width
                ops.append((offset, end))
        elif name in ("multicolumn", "multirow"):
            end = i
            for _ in range(2):
                group = read_group(raw, end)
                if group is None:
                    break
                end = skip_space(raw, group[1])
            ops.append((offset, end))
        elif name in ("textcolor", "hypertarget"):
            group = read_group(raw, i)
            if group is not None:
                ops.append((offset, group[1]))
        elif name == "hyperref":
            optional = read_group(raw, i, "[")
            if optional is not None:
                ops.append((offset, optional[1]))
        elif name in _UNPRINTED:
            ops.append((offset, _arguments_end(raw, i, _UNPRINTED[name])))
        elif name in _LAYOUT_ARGUMENTS:
            optional = read_group(raw, i, "[")
            end = skip_space(raw, optional[1]) if optional else i
            for _ in range(_LAYOUT_ARGUMENTS[name]):
                group = read_group(raw, skip_space(raw, end))
                if group is None:
                    break
                end = group[1]
            ops.append((offset, end))
        elif name in ("section", "subsection", "subsubsection", "paragraph", "subparagraph"):
            group = read_group(raw, skip_space(raw, i + 1) if raw.startswith("*", i) else i)
            if group is not None:
                headings.append(group[1] - 1)
        elif name in ("kern", "hskip", "vskip"):
            length = _GLUE_LENGTH.match(raw, i)
            if length is not None:
                ops.append((offset, length.end()))
        elif name == "documentclass":
            group = read_group(raw, i)
            if group is not None:
                ops.append((offset, group[1]))
    for start, end in ops:
        _mask(text, start, end)
    raw = "".join(text)
    raw = re.sub(r"\\([A-Za-z]+)\*?", lambda m: "|" * len(m.group(0)), raw)
    raw = re.sub(r"\\\\(?:\[[^\]]*\])?", lambda m: "|" * len(m.group(0)), raw)
    # ``{\bfseries bold}ly``: braces between two letters do not end the word; ``}{`` ends it only between two arguments of one command
    text, opened, argument = list(raw), [], False
    for at in headings:
        text[at] = "&"
    for i, ch in enumerate(raw):
        if ch == "{":
            before = raw[i - 1 : i]
            opened.append(before in ("|", "]") or (before == "}" and argument))
            if before == "}" and argument:
                text[i] = "&"
        elif ch == "}" and opened:
            argument = opened.pop()
    raw = "".join(text)
    raw = re.sub(r"(?<=[A-Za-z\0])[{}\0]+(?=[A-Za-z])", lambda m: "\0" * len(m[0]), raw)
    out: list[list[tuple[str, int]]] = []
    current: list[tuple[str, int]] = []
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
        current.append((normalized, match.start()))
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


def missing_passages(source: WordSource, paragraphs: Iterable[str]) -> list[tuple[int, str]]:
    """Source token passages absent from every DOCX paragraph, as ``(flat_line, text)`` pairs."""
    grams = _doc_ngrams(paragraphs)
    tex = source.tex
    missing: list[tuple[int, str]] = []
    for segment in _segments(tex):
        if not segment:
            continue
        n = min(3, len(segment))
        words = [word for word, _ in segment]
        absent = [i for i in range(len(words) - n + 1) if tuple(words[i : i + n]) not in grams]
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
            text = " ".join(words[first : last + n])
            missing.append((line, text))
    return missing
