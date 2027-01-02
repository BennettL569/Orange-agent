"""TeX / BibTeX / biber log parsing into structured errors and warnings (``docs/dev/WRITING.md`` §6).

Errors (with ``-file-line-error``): ``./sections/intro.tex:12: Undefined control sequence.``; errors
TeX prints without a location (``! Emergency stop.``) take the line of the following ``l.<n>``.
A character no font can print is ``missing_character`` — LaTeX's ``Unicode character … not set up``,
the CJK fonts' ``No glyph`` / font-plane errors, and every ``Missing character:`` line (all engines,
also zh-CN papers): a lost character fails the build, never a PDF with a gap. A
``==> Fatal error occurred`` line is dropped when another error was already found.
Warnings: undefined references and citations, multiply defined labels, overfull boxes with their amount
(the file comes from TeX's ``(file`` … ``)`` nesting, a heuristic; the words of the box, which TeX prints
below its message, are not read: they may hold parentheses), floats and pages that are too tall,
``LaTeX Warning: There were undefined references``.
``.blg`` files of biber (``ERROR -`` / ``WARN -``) and BibTeX (``Warning--``, ``I couldn't open``) are
read too. Paths of the build folder are mapped back to the paper's files with ``file_map``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

__all__ = [
    "MAX_HEAD_LINE_BYTES",
    "MAX_HEAD_MISSING_BYTES",
    "MAX_HEAD_MISSING_LINES",
    "MAX_LOG_BYTES",
    "LogIssue",
    "LogReport",
    "parse_blg",
    "parse_log",
    "read_log",
]

MAX_LOG_BYTES = 16 * 1024 * 1024
MAX_HEAD_MISSING_LINES = 1000
MAX_HEAD_MISSING_BYTES = 256 * 1024
MAX_HEAD_LINE_BYTES = 4096
_HEAD_OVERFLOW_LINE = "! Orange: missing-character lines dropped from truncated log."
_FILE_LINE = re.compile(
    r"^(?P<file>(?:\./)?[^\s:()][^:\n]*?\.(?:tex|sty|cls|bbl|aux|def|cfg|ltx|clo|fd|toc|bcf)):(?P<line>\d+): (?P<msg>.+)$"
)
_BANG = re.compile(r"^!(?: |(?=pdfTeX error))(?P<msg>.+)$")  # "!pdfTeX error: ... Font ... not found"
_L_LINE = re.compile(r"^l\.(?P<line>\d+)")
_UNDEF_REF = re.compile(
    r"LaTeX Warning: Reference [`'‘](?P<key>[^'’]+)['’] on page \d+ undefined on input line (?P<line>\d+)"
)
_UNDEF_CITE = re.compile(
    r"(?:LaTeX|Package natbib|Package biblatex) Warning: Citation [`'‘\"](?P<key>[^'’\"]+)['’\"] (?:on page \d+ )?undefined"
    r"(?: on input line (?P<line>\d+))?"
)
_MULTI_LABEL = re.compile(r"LaTeX Warning: Label [`'‘](?P<key>[^'’]+)['’] multiply defined")
_OVERFULL = re.compile(
    r"^(?P<kind>Overfull|Underfull) \\(?P<box>[hv])box \((?P<amount>[^)]*)\) .*?lines? (?P<line>\d+)(?:--(?P<end>\d+))?"
)
_POINTS = re.compile(r"(?P<points>\d+(?:\.\d+)?)pt ")
_FLOAT_TOO_LARGE = re.compile(
    r"LaTeX Warning: Float too large for page by (?P<points>\d+(?:\.\d+)?)pt on input line (?P<line>\d+)"
)
_PAGE_TOO_TALL = re.compile(
    r"^Overfull \\vbox \((?P<points>\d+(?:\.\d+)?)pt too high\) has occurred while \\output is active"
)
_PAGE_OUT = re.compile(r"\[(?P<page>\d+)")
_NOT_TEXT = re.compile(r"\[\]|\\[^\s\\]+/\S+|[\s$|]")
_UNDEF_SUMMARY = re.compile(r"LaTeX Warning: There were undefined references")
_PAGES = re.compile(r"Output written on \S+ \((?P<pages>\d+) pages?")
_FILE_OPEN = re.compile(
    r"\((?P<path>(?:\./|/|[A-Za-z0-9_-]+/)?[^\s()]+\.(?:tex|sty|cls|cfg|def|clo|fd|bbl|aux|ldf|ltx|out|toc|bcf))"
)
_BIBTEX_LINE = re.compile(r"---line (?P<line>\d+) of file (?P<file>\S+)")
_VALUE_KEY = re.compile(r"Unknown value key [`'‘](?P<key>[^'’]+)['’]")
_UNICODE_CHAR = re.compile(r"LaTeX Error: Unicode character (?P<char>.+?) \((?P<cp>U\+[0-9A-F]+)\)")
_NO_GLYPH = re.compile(r"Package orange-cjk Error: No glyph for character (?P<plane>[0-9a-f]+)/(?P<code>\d+)")
_FONT_PLANE = re.compile(r"Font C70/\S*?/(?P<plane>[0-9a-f]{2,4})=\S+ .*not loadable")
_MISSING_CHAR = re.compile(
    r"^Missing character: There is no (?P<char>.+?)(?: \((?P<cp>U\+[0-9A-F]+)\))? in font (?P<font>.+?)[!.]?\s*$"
)
#: Categories of a character nothing visible is lost with (control, format, space / line / paragraph).
_INVISIBLE = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp"})

Kind = Literal[
    "error",
    "unknown_value_key",
    "missing_character",
    "missing_characters_truncated",
    "undefined_reference",
    "undefined_citation",
    "duplicate_label",
    "overfull_box",
    "underfull_box",
    "float_too_large",
    "page_too_tall",
    "undefined_references_summary",
    "bibliography_error",
    "bibliography_warning",
]


class LogIssue(BaseModel):
    severity: Literal["error", "warning"]
    kind: Kind
    message: str
    file: str | None = None
    line: int | None = None
    key: str | None = None
    char: str | None = None
    """The character TeX could not print (``missing_character``), when it is known."""
    plane: int | None = None
    """The CJK font plane of a ``not loadable`` font error (no single character)."""
    points: float | None = None
    """How much an overfull box is too wide or too high, in TeX points."""
    sideways: bool = False
    """An overfull ``\\hbox``: too wide, not too high."""
    end_line: int | None = None
    """The last line of the paragraph of a box (``at lines 11--13``); less than ``line`` when the
    paragraph began in another file."""
    in_paragraph: bool = False
    """The box is a line of running text, not a display, a table or a box of its own."""
    has_text: bool = False
    """The box holds words, not only other boxes: text in a table is too wide for its column, not the table."""
    page: int | None = None
    """The page being put out (``page_too_tall``)."""


class LogReport(BaseModel):
    errors: list[LogIssue] = Field(default_factory=list)
    warnings: list[LogIssue] = Field(default_factory=list)
    pages: int | None = None
    truncated: bool = False

    def as_json(self) -> dict[str, object]:
        return self.model_dump(mode="json")


def _match_missing_char_line(line: str) -> tuple[re.Match[str], str | None, int | None, bool] | None:
    """Match a real ``Missing character:`` diagnostic at the start of ``line``, optionally after
    ``"! "`` or TeX's ``"<file>:<line>: "`` prefix. Returns ``(match, file, line, is_bang)``."""
    if (mc := _MISSING_CHAR.match(line)) is not None:
        return mc, None, None, False
    if (m := _FILE_LINE.match(line)) is not None:
        if (mc := _MISSING_CHAR.match(m.group("msg"))) is not None:
            return mc, m.group("file"), int(m.group("line")), False
    elif (b := _BANG.match(line)) is not None:
        if (mc := _MISSING_CHAR.match(b.group("msg"))) is not None:
            return mc, None, None, True
    return None


def _is_missing_char_prefix(prefix: str) -> bool:
    """Whether an overlong line prefix begins like a real ``Missing character:`` diagnostic."""
    if prefix.startswith(("Missing character:", "! Missing character:")):
        return True
    m = _FILE_LINE.match(prefix)
    return m is not None and m.group("msg").startswith("Missing character:")


def _missing_char_info(mc: re.Match[str]) -> tuple[str | None, str, tuple[str, str]] | None:
    """``(char_or_none, display_key, dedupe_key)`` of a ``Missing character:`` match, or ``None``
    for ``nullfont`` and invisible characters."""
    font = mc.group("font")
    if font == "nullfont":
        return None
    cp = int(mc.group("cp")[2:], 16) if mc.group("cp") else None
    text = mc.group("char")
    if cp is not None:
        c = _char(cp)
    elif len(text) == 1 and text != "\ufffd":
        c = text
    else:
        c = None
    if c is not None:
        if unicodedata.category(c) in _INVISIBLE or 0xFE00 <= ord(c) <= 0xFE0F:
            return None  # nothing visible is lost
        return c, _char_key(c), ("c", c)
    key = f"U+{cp:04X}" if cp is not None else f"\ufffd ({font})"
    return None, key, ("f", font)


def read_log(path: Path) -> tuple[str, bool]:
    """The log's tail and whether it was cut. Keep real lost-character diagnostics from the head
    (skipping ``nullfont``, invisible and duplicate ones before counting), bounded in both line count
    and bytes; if any real missing-character diagnostic in the head cannot be kept, prepend a
    sentinel line so :func:`parse_log` reports an error rather than passing silently."""
    try:
        with path.open("rb") as log:
            size = log.seek(0, 2)
            cut = size - MAX_LOG_BYTES
            log.seek(0)
            if cut <= 0:
                return log.read().decode("utf-8", "replace"), False
            head_byte_limit = min(MAX_HEAD_MISSING_BYTES, MAX_LOG_BYTES)
            head: list[bytes] = []
            head_bytes = 0
            seen: set[tuple[str, str]] = set()
            overflow = False
            offset = 0
            while offset < cut:
                chunk = log.readline(MAX_HEAD_LINE_BYTES + 1)
                if not chunk:
                    break
                next_offset = offset + len(chunk)
                complete = chunk.endswith(b"\n") or next_offset >= size
                if not complete:
                    if _is_missing_char_prefix(chunk.decode("utf-8", "replace")):
                        overflow = True
                        break
                    offset = next_offset
                    while offset < cut:
                        discard = log.readline(65536)
                        if not discard:
                            offset = cut
                            break
                        offset += len(discard)
                        if discard.endswith(b"\n"):
                            break
                    continue
                matched = None
                if b"Missing character:" in chunk:  # almost no line has it: skip the slower match
                    matched = _match_missing_char_line(chunk.decode("utf-8", "replace"))
                if matched is not None:
                    info = _missing_char_info(matched[0])
                    if info is not None and info[2] not in seen:
                        # A line crossing the cut continues in the tail.
                        kept = chunk[: cut - offset]
                        if len(head) >= MAX_HEAD_MISSING_LINES or head_bytes + len(kept) > head_byte_limit:
                            overflow = True
                            break
                        seen.add(info[2])
                        head.append(kept)
                        head_bytes += len(kept)
                offset = next_offset
            log.seek(cut)
            tail = log.read(MAX_LOG_BYTES)
            if overflow:
                head.insert(0, (_HEAD_OVERFLOW_LINE + "\n").encode("utf-8"))
            data = b"".join(head) + tail
    except OSError:
        return "", False
    return data.decode("utf-8", "replace"), True


def _map(file: str | None, file_map: Mapping[str, str]) -> str | None:
    if file is None:
        return None
    norm = file.removeprefix("./")
    return file_map.get(norm, norm)


def _char(cp: int) -> str | None:
    """A log message can name a code point outside Unicode or a surrogate unsafe for UTF-8."""
    return None if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF else chr(cp)


def _char_key(c: str) -> str:
    return f"{c} (U+{ord(c):04X})"


def _classify(msg: str) -> tuple[Kind, str | None, str | None, int | None]:
    """``(kind, key, char, plane)`` of an error message: a character no font can print
    (``missing_character``), an unknown value key, or a plain error. ``message`` stays the raw text
    (the compile fixer reads it)."""
    if (m := _UNICODE_CHAR.search(msg)) is not None:
        cp = int(m.group("cp")[2:], 16)
    elif (m := _NO_GLYPH.search(msg)) is not None:
        cp = int(m.group("plane"), 16) * 256 + int(m.group("code"))
    elif (m := _FONT_PLANE.search(msg)) is not None:
        plane = int(m.group("plane"), 16)
        return "missing_character", f"U+{plane:02X}00–U+{plane:02X}FF", None, plane
    elif (m := _VALUE_KEY.search(msg)) is not None:
        return "unknown_value_key", m.group("key"), None, None
    else:
        return "error", None, None, None
    c = _char(cp)
    return "missing_character", _char_key(c) if c is not None else f"U+{cp:04X}", c, None


def parse_log(text: str, *, file_map: Mapping[str, str] | None = None, truncated: bool = False) -> LogReport:
    """Structured issues of a ``.log`` (see the module docstring)."""
    fmap = file_map or {}
    report = LogReport(truncated=truncated)
    stack: list[str] = []
    lines = text.splitlines()
    seen: set[tuple[str, str | None, int | None, str]] = set()
    reported_chars: set[str] = set()
    unknown_fonts: set[str] = set()

    def add(issue: LogIssue) -> None:
        # the fatal line only repeats that the build failed: keep it when it is the only error
        if (
            issue.severity == "error"
            and issue.message.strip().startswith("==> Fatal error occurred")
            and report.errors
        ):
            return
        mark = (issue.kind, issue.file, issue.line, issue.message)
        if mark in seen:
            return
        seen.add(mark)
        (report.errors if issue.severity == "error" else report.warnings).append(issue)

    def missing_character(
        mc: re.Match[str], msg: str, *, file: str | None = None, lineno: int | None = None
    ) -> None:
        info = _missing_char_info(mc)
        if info is None:
            return
        c, key, dedupe_key = info
        if dedupe_key[0] == "c":
            if dedupe_key[1] in reported_chars:
                return  # one issue per character, whatever font reports it
            reported_chars.add(dedupe_key[1])
        else:
            if dedupe_key[1] in unknown_fonts:
                return  # an unknown character once per font
            unknown_fonts.add(dedupe_key[1])
        add(
            LogIssue(
                severity="error",
                kind="missing_character",
                message=msg[:500],
                file=file,
                line=lineno,
                char=c,
                key=key,
            )
        )

    words_end = -1
    for idx, line in enumerate(lines):
        if idx <= words_end:
            continue  # the words of a box
        if line.strip() == _HEAD_OVERFLOW_LINE:
            add(
                LogIssue(
                    severity="error",
                    kind="missing_characters_truncated",
                    message=_HEAD_OVERFLOW_LINE.removeprefix("! "),
                )
            )
        elif (mc := _MISSING_CHAR.match(line)) is not None:
            missing_character(mc, line.strip())
        elif m := _FILE_LINE.match(line):
            msg = m.group("msg").strip()
            file = _map(m.group("file"), fmap)
            lineno = int(m.group("line"))
            if (mc := _MISSING_CHAR.match(m.group("msg"))) is not None:
                missing_character(mc, msg, file=file, lineno=lineno)
            else:
                kind, key, char, plane = _classify(msg)
                add(
                    LogIssue(
                        severity="error",
                        kind=kind,
                        message=msg[:500],
                        file=file,
                        line=lineno,
                        key=key,
                        char=char,
                        plane=plane,
                    )
                )
        else:
            b = _BANG.match(line)
            if b:
                msg = b.group("msg").strip()
                lineno = None
                for follow in lines[idx + 1 : idx + 12]:
                    lm = _L_LINE.match(follow)
                    if lm:
                        lineno = int(lm.group("line"))
                        break
                file = _map(stack[-1], fmap) if stack else None
                if (mc := _MISSING_CHAR.match(b.group("msg"))) is not None:
                    missing_character(mc, msg, file=file, lineno=lineno)
                else:
                    kind, key, char, plane = _classify(msg)
                    add(
                        LogIssue(
                            severity="error",
                            kind=kind,
                            message=msg[:500],
                            file=file,
                            line=lineno,
                            key=key,
                            char=char,
                            plane=plane,
                        )
                    )
        current = _map(stack[-1], fmap) if stack else None
        if (w := _UNDEF_REF.search(line)) is not None:
            add(
                LogIssue(
                    severity="warning",
                    kind="undefined_reference",
                    message=line.strip()[:300],
                    file=current,
                    line=int(w.group("line")),
                    key=w.group("key"),
                )
            )
        elif (w := _UNDEF_CITE.search(line)) is not None:
            add(
                LogIssue(
                    severity="warning",
                    kind="undefined_citation",
                    message=line.strip()[:300],
                    file=current,
                    line=int(w.group("line")) if w.group("line") else None,
                    key=w.group("key"),
                )
            )
        elif (w := _MULTI_LABEL.search(line)) is not None:
            add(
                LogIssue(
                    severity="warning", kind="duplicate_label", message=line.strip()[:300], key=w.group("key")
                )
            )
        elif (w := _OVERFULL.match(line)) is not None:
            kind: Kind = "overfull_box" if w.group("kind") == "Overfull" else "underfull_box"
            if w.group("box") == "h":  # TeX ends the words with a line " []"
                words_end = next((n for n, x in enumerate(lines[idx + 1 : idx + 40], idx + 1) if x == " []"), idx)
            add(
                LogIssue(
                    severity="warning",
                    kind=kind,
                    message=line.strip()[:300],
                    file=current,
                    line=int(w.group("line")),
                    points=float(pts["points"]) if (pts := _POINTS.match(w.group("amount"))) else None,
                    sideways=w.group("box") == "h",
                    end_line=int(w.group("end")) if w.group("end") else None,
                    in_paragraph=") in paragraph at line" in line,
                    has_text=bool(_NOT_TEXT.sub("", lines[idx + 1])) if idx + 1 < len(lines) else False,
                )
            )
        elif (w := _FLOAT_TOO_LARGE.search(line)) is not None:
            add(
                LogIssue(
                    severity="warning",
                    kind="float_too_large",
                    message=line.strip()[:300],
                    file=current,
                    line=int(w.group("line")),
                    points=float(w.group("points")),
                )
            )
        elif (w := _PAGE_TOO_TALL.match(line)) is not None:
            page = next((p for x in lines[idx + 1 : idx + 12] if (p := _PAGE_OUT.search(x))), None)
            add(
                LogIssue(
                    severity="warning",
                    kind="page_too_tall",
                    message=line.strip()[:300],
                    points=float(w.group("points")),
                    page=int(page["page"]) if page else None,
                )
            )
        elif _UNDEF_SUMMARY.search(line):
            add(LogIssue(severity="warning", kind="undefined_references_summary", message=line.strip()[:300]))
        if (p := _PAGES.search(line)) is not None:
            report.pages = int(p.group("pages"))
        # TeX's file nesting: "(./sections/intro.tex" opens, ")" closes
        pos = 0
        while pos < len(line):
            ch = line[pos]
            if ch == "(":
                fm = _FILE_OPEN.match(line, pos)
                if fm:
                    stack.append(fm.group("path"))
                    pos = fm.end()
                    continue
                stack.append("")  # a parenthesis in a message: keep the nesting balanced
            elif ch == ")" and stack:
                stack.pop()
            pos += 1
        stack = [s for s in stack if s] if len(stack) > 200 else stack
    # empty entries were placeholders for parentheses in messages; files only
    return report


def parse_blg(text: str, *, file_map: Mapping[str, str] | None = None) -> LogReport:
    """Issues of a biber / BibTeX ``.blg``."""
    fmap = file_map or {}
    report = LogReport()
    for line in text.splitlines():
        stripped = line.strip()
        if " ERROR - " in line or stripped.startswith("ERROR -"):
            report.errors.append(
                LogIssue(severity="error", kind="bibliography_error", message=stripped[:400])
            )
        elif " WARN - " in line or stripped.startswith("WARN -"):
            report.warnings.append(
                LogIssue(severity="warning", kind="bibliography_warning", message=stripped[:400])
            )
        elif stripped.startswith("Warning--"):
            m = re.search(r'entry for "(?P<key>[^"]+)"', stripped)
            report.warnings.append(
                LogIssue(
                    severity="warning",
                    kind="undefined_citation" if m else "bibliography_warning",
                    message=stripped[:400],
                    key=m.group("key") if m else None,
                )
            )
        elif (m := _BIBTEX_LINE.search(stripped)) is not None:
            report.errors.append(
                LogIssue(
                    severity="error",
                    kind="bibliography_error",
                    message=stripped[: m.start()][:400] or stripped[:400],
                    file=_map(m.group("file"), fmap),
                    line=int(m.group("line")),
                )
            )
        elif stripped.startswith(("I couldn't open", "I found no")):
            report.errors.append(
                LogIssue(
                    severity="error",
                    kind="bibliography_error",
                    message=stripped[:400],
                    file=_map("library.bib", fmap),
                )
            )
    return report
