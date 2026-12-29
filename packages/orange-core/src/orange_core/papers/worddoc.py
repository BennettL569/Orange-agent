"""DOCX package helpers for Word export (standard library only)."""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from collections.abc import Iterable
from xml.etree import ElementTree

from orange_core.papers.texscan import control_words, printed_text, read_group, skip_space
from orange_core.papers.wordtex import WordSource

__all__ = ["build_reference_docx", "check_reference_docx", "docx_text", "missing_passages"]

MAX_REFERENCE_PACKED = 20 * 1024 * 1024
MAX_REFERENCE_UNPACKED = 100 * 1024 * 1024
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_TOKEN = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)*|[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_DOCTYPE = re.compile(br"<!\s*DOCTYPE", re.IGNORECASE)
_BODY_FONT = '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman" w:eastAsia="宋体"/>'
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


def _black(style: str) -> str:
    return re.sub(r"<w:color\b[^>]*/>", '<w:color w:val="000000"/>', style)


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


def _table_patch(style: str) -> str:
    borders = (
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="12" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="single" w:sz="12" w:space="0" w:color="auto"/>'
        "</w:tblBorders>"
    )
    style = re.sub(r"<w:tblBorders\b.*?</w:tblBorders>", "", style, flags=re.DOTALL)
    if "<w:tblInd" in style:
        style = style.replace("<w:tblInd", borders + "<w:tblInd", 1)
    elif "<w:tblPr" in style:
        style = re.sub(r"(<w:tblPr\b[^>]*>)", r"\1" + borders, style, count=1)
    else:
        style = style.replace("</w:style>", "<w:tblPr>" + borders + "</w:tblPr></w:style>")
    first_row = (
        '<w:tblStylePr w:type="firstRow"><w:trPr><w:cantSplit/></w:trPr><w:tcPr><w:tcBorders>'
        '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="auto"/>'
        "</w:tcBorders></w:tcPr></w:tblStylePr>"
    )
    if 'w:type="firstRow"' not in style:
        style = style.replace("</w:style>", first_row + "</w:style>")
    return style


def _styles_xml(data: bytes, language: str) -> bytes:
    text = data.decode("utf-8")
    text = re.sub(r"<w:rFonts\b[^>]*majorEastAsia[^>]*/>", _HEAD_FONT, text)
    text = re.sub(r"<w:rFonts\b[^>]*minorEastAsia[^>]*/>", _BODY_FONT, text)
    for style_id, size in (("Title", 36), ("Heading1", 28), ("Heading2", 24), ("Heading3", 24)):
        text = _style(text, style_id, lambda s, size=size: _size_patch(_black(_font_patch(s, _HEAD_FONT)), size))
    text = _style(text, "Normal", lambda s: _font_patch(s, _BODY_FONT))
    for style_id in ("ImageCaption", "TableCaption"):
        text = _style(text, style_id, lambda s: _centred(s, upright=True))
    text = _style(text, "CaptionedFigure", _centred)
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


def _mask(text: str, start: int, end: int) -> None:
    for i in range(max(0, start), min(len(text), end)):
        if text[i] not in "\r\n":
            text[i] = "|"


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
        if raw.startswith("\\[", i) or raw.startswith("\\(", i):
            closer = "\\]" if raw[i + 1] == "[" else "\\)"
            end = raw.find(closer, i + 2)
            end = len(raw) if end < 0 else end + 2
            _mask(text, i, end)
            raw = "".join(text)
            i = end
            continue
        if raw[i] == "$" and (i == 0 or raw[i - 1] != "\\"):
            double = i + 1 < len(raw) and raw[i + 1] == "$"
            start = i + (2 if double else 1)
            marker = "$$" if double else "$"
            end = raw.find(marker, start)
            end = len(raw) if end < 0 else end + len(marker)
            _mask(text, i, end)
            raw = "".join(text)
            i = end
            continue
        i += 1


def _segments(tex: str) -> list[list[tuple[str, int]]]:
    text = list(printed_text(tex))
    _mask_math(text)
    raw = "".join(text)
    ops: list[tuple[int, int]] = []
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
        elif name == "documentclass":
            group = read_group(raw, i)
            if group is not None:
                ops.append((offset, group[1]))
    for start, end in ops:
        _mask(text, start, end)
    raw = "".join(text)
    raw = re.sub(r"\\([A-Za-z]+)\*?", lambda m: "|" * len(m.group(0)), raw)
    raw = re.sub(r"\\\\(?:\[[^\]]*\])?", lambda m: "|" * len(m.group(0)), raw)
    out: list[list[tuple[str, int]]] = []
    current: list[tuple[str, int]] = []
    pattern = _TOKEN.pattern + r"|[|&{}]|\n"
    for match in re.finditer(pattern, raw):
        token = match.group(0)
        if token[0] in "|&{}\n":
            if current:
                out.append(current)
                current = []
            continue
        normalized = unicodedata.normalize("NFKC", token).casefold()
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
        tokens = [unicodedata.normalize("NFKC", m.group(0)).casefold() for m in _TOKEN.finditer(paragraph)]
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
