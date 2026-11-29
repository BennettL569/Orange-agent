"""TeX / BibTeX / biber log parsing into structured errors and warnings (``docs/dev/WRITING.md`` §6).

Errors (with ``-file-line-error``): ``./sections/intro.tex:12: Undefined control sequence.``; errors
TeX prints without a location (``! Emergency stop.``) take the line of the following ``l.<n>``.
Warnings: undefined references and citations, multiply defined labels, overfull boxes (the file comes
from TeX's ``(file`` … ``)`` nesting, a heuristic), ``LaTeX Warning: There were undefined references``.
``.blg`` files of biber (``ERROR -`` / ``WARN -``) and BibTeX (``Warning--``, ``I couldn't open``) are
read too. Paths of the build folder are mapped back to the paper's files with ``file_map``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

__all__ = ["LogIssue", "LogReport", "parse_blg", "parse_log", "read_log"]

MAX_LOG_BYTES = 16 * 1024 * 1024
_FILE_LINE = re.compile(
    r"^(?P<file>(?:\./)?[^\s:()][^:\n]*?\.(?:tex|sty|cls|bbl|aux|def|cfg|ltx|clo|fd|toc|bcf)):(?P<line>\d+): (?P<msg>.+)$"
)
_BANG = re.compile(r"^! (?P<msg>.+)$")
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
    r"^(?P<kind>Overfull|Underfull) \\[hv]box \((?P<amount>[^)]*)\) .*?lines? (?P<line>\d+)"
)
_UNDEF_SUMMARY = re.compile(r"LaTeX Warning: There were undefined references")
_PAGES = re.compile(r"Output written on \S+ \((?P<pages>\d+) pages?")
_FILE_OPEN = re.compile(
    r"\((?P<path>(?:\./|/|[A-Za-z0-9_-]+/)?[^\s()]+\.(?:tex|sty|cls|cfg|def|clo|fd|bbl|aux|ldf|ltx|out|toc|bcf))"
)
_BIBTEX_LINE = re.compile(r"---line (?P<line>\d+) of file (?P<file>\S+)")
_VALUE_KEY = re.compile(r"Unknown value key [`'‘](?P<key>[^'’]+)['’]")

Kind = Literal[
    "error",
    "unknown_value_key",
    "undefined_reference",
    "undefined_citation",
    "duplicate_label",
    "overfull_box",
    "underfull_box",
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


class LogReport(BaseModel):
    errors: list[LogIssue] = Field(default_factory=list)
    warnings: list[LogIssue] = Field(default_factory=list)
    pages: int | None = None
    truncated: bool = False

    def as_json(self) -> dict[str, object]:
        return self.model_dump(mode="json")


def read_log(path: Path) -> tuple[str, bool]:
    """The log's text (at most :data:`MAX_LOG_BYTES`, the tail if longer) and whether it was cut."""
    try:
        data = path.read_bytes()
    except OSError:
        return "", False
    truncated = len(data) > MAX_LOG_BYTES
    if truncated:
        data = data[-MAX_LOG_BYTES:]
    return data.decode("utf-8", "replace"), truncated


def _map(file: str | None, file_map: Mapping[str, str]) -> str | None:
    if file is None:
        return None
    norm = file.removeprefix("./")
    return file_map.get(norm, norm)


def parse_log(text: str, *, file_map: Mapping[str, str] | None = None, truncated: bool = False) -> LogReport:
    """Structured issues of a ``.log`` (see the module docstring)."""
    fmap = file_map or {}
    report = LogReport(truncated=truncated)
    stack: list[str] = []
    lines = text.splitlines()
    seen: set[tuple[str, str | None, int | None, str]] = set()

    def add(issue: LogIssue) -> None:
        mark = (issue.kind, issue.file, issue.line, issue.message)
        if mark in seen:
            return
        seen.add(mark)
        (report.errors if issue.severity == "error" else report.warnings).append(issue)

    for idx, line in enumerate(lines):
        m = _FILE_LINE.match(line)
        if m:
            msg = m.group("msg").strip()
            key = _VALUE_KEY.search(msg)
            add(
                LogIssue(
                    severity="error",
                    kind="unknown_value_key" if key else "error",
                    message=msg[:500],
                    file=_map(m.group("file"), fmap),
                    line=int(m.group("line")),
                    key=key.group("key") if key else None,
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
                key = _VALUE_KEY.search(msg)
                add(
                    LogIssue(
                        severity="error",
                        kind="unknown_value_key" if key else "error",
                        message=msg[:500],
                        file=_map(stack[-1], fmap) if stack else None,
                        line=lineno,
                        key=key.group("key") if key else None,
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
            add(
                LogIssue(
                    severity="warning",
                    kind=kind,
                    message=line.strip()[:300],
                    file=current,
                    line=int(w.group("line")),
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
