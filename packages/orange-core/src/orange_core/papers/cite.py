r"""Citation gate (plan §5.11; ``docs/dev/WRITING.md`` §5).

Section text cites **only** as ``[@citekey]`` — one key or several (``[@a; @b]``, ``[@a, @b]``), one
key optionally with a locator: a label and a page or part (``[@a, p. 12]``, ``[@a, pp. 3–5]``,
``[@a, sec. 3.2]``, ``[@a, 第 3 页]``), nothing else, so no result can hide in a locator. The gate, on
the code view of the body (comments, verbatim text and URLs left out):

* resolves every key against ``references/library.json``: unknown keys, unverified entries and
  retracted entries are errors; an entry whose retraction status nobody could determine (no DOI, a
  DOI no service knows, or the check was not possible) and an entry with an expression of concern
  are warnings shown to the user;
* refuses raw citation and bibliography commands — every control word whose name contains ``cite``
  (``\cite``, ``\Citealp``, ``\citetalias``, ``\textcites``, ``\nocite`` …), ``bibliograph`` or
  ``bibresource``, and ``\bibitem``, ``\bibentry``: they would bypass the gate;
* counts ``\todo{}`` markers (a missing citation is written as ``\todo{…}`` while drafting); they are
  allowed in a build but block the submittable state;
* reports malformed citations (``[@]``, an unclosed ``[@…``, a key with characters a citekey cannot
  have, several keys with a locator).

:func:`convert_citations` rewrites the spans into the template's cite command (``\citep{a,b}``,
``\cite[p.~12]{a}``) at the same offsets — line numbers stay those of the source. :func:`render_bib`
writes ``library.bib`` with exactly the cited, citable entries.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, Field

from orange_core.literature.bibtex import escape_latex
from orange_core.literature.library import CITEKEY_RE, LibraryEntry, render_bibtex
from orange_core.literature.service import IssueCode
from orange_core.papers.texscan import LineIndex, code_view, control_words

__all__ = [
    "BIB_FILE",
    "CitationSpan",
    "CiteFinding",
    "CiteReport",
    "check_citations",
    "convert_citations",
    "find_citations",
    "locator_ok",
    "render_bib",
]

BIB_FILE = "library.bib"
_RAW_CITE_PARTS = ("cite", "bibliograph", "bibresource")
_RAW_CITE_NAMES = frozenset({"bibitem", "bibentry", "bibdata", "bibstyle"})
_KEY_CHARS = re.compile(r"^@([A-Za-z0-9_][A-Za-z0-9_:.\-+/]*)$")
_RANGE = r"(?:\s*(?:-|–|--|—)\s*{part})?"
#: A locator is a label and one page or part, or a range of them: nothing a result could hide in.
_LOCATOR_RES = (
    # pages: integers or roman numerals
    re.compile(
        r"^(?:p|pp|page|pages)\.?\s*(?:\d{1,5}|[ivxlcdm]{1,8})"
        + _RANGE.format(part=r"(?:\d{1,5}|[ivxlcdm]{1,8})")
        + "$",
        re.IGNORECASE,
    ),
    # parts: numbered like 3, 3.2, A.1, IV
    re.compile(
        r"^(?:sec|secs|section|sections|§|§§|ch|chap|chapter|chapters|fig|figs|figure|figures|tab|tabs|table|"
        r"tables|eq|eqs|eqn|equation|equations|thm|theorem|lem|lemma|prop|proposition|cor|corollary|def|"
        r"definition|alg|algorithm|app|appendix|line|lines|vol|no|art|para|n|fn|note)\.?\s*"
        r"[0-9A-Za-z]{1,6}(?:\.[0-9A-Za-z]{1,6}){0,3}"
        + _RANGE.format(part=r"[0-9A-Za-z]{1,6}(?:\.[0-9A-Za-z]{1,6}){0,3}")
        + "$",
        re.IGNORECASE,
    ),
    # Chinese: 第 3 页, 第 3–5 页 (pages: integers), 第 2 章, 第 4 节, 第 3.2 节
    re.compile(r"^第\s*\d{1,5}" + _RANGE.format(part=r"\d{1,5}") + r"\s*页$"),
    re.compile(
        r"^第\s*\d{1,5}(?:\.\d{1,3}){0,2}"
        + _RANGE.format(part=r"\d{1,5}(?:\.\d{1,3}){0,2}")
        + r"\s*[章节条款]$"
    ),
)
_SPAN_START = re.compile(r"\[@")

Severity = Literal["error", "warning", "todo"]


class CiteFinding(BaseModel):
    file: str
    line: int
    column: int
    code: Literal[
        "unknown_citekey",
        "unverified_citekey",
        "retracted_citekey",
        "retraction_unknown",
        "expression_of_concern",
        "raw_cite_command",
        "malformed_citation",
        "todo",
    ]
    severity: Severity
    citekey: str | None = None
    token: str | None = None


class CiteReport(BaseModel):
    files: list[str] = Field(default_factory=list)
    cited: list[str] = Field(default_factory=list)
    """Every cited key, in order of first appearance."""
    bib_keys: list[str] = Field(default_factory=list)
    """Cited keys that are citable (they go into library.bib)."""
    findings: list[CiteFinding] = Field(default_factory=list)
    bib_written: bool = True
    """Whether ``library.bib`` was written (false for a read-only workspace: the check still runs)."""

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warnings(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def todos(self) -> int:
        return sum(1 for f in self.findings if f.severity == "todo")

    @property
    def ok(self) -> bool:
        """No error (warnings and \\todo markers are allowed while drafting)."""
        return self.errors == 0

    @property
    def submittable(self) -> bool:
        return self.errors == 0 and self.todos == 0

    def as_json(self) -> dict[str, object]:
        data = self.model_dump(mode="json")
        data.update(
            ok=self.ok,
            submittable=self.submittable,
            errors=self.errors,
            warnings=self.warnings,
            todos=self.todos,
        )
        return data


@dataclass
class CitationSpan:
    start: int
    end: int
    keys: list[str] = field(default_factory=list)
    locator: str | None = None
    problem: str | None = None


def _raw_cite(name: str) -> bool:
    folded = name.casefold()
    return name in _RAW_CITE_NAMES or any(part in folded for part in _RAW_CITE_PARTS)


def locator_ok(locator: str) -> bool:
    """Whether ``locator`` is a label with a page or part (``p. 12``, ``sec. 3.2``, ``第 3 页``)."""
    text = " ".join(locator.replace("~", " ").split())
    return len(text) <= 40 and any(r.match(text) for r in _LOCATOR_RES)


def _parse_span(inner: str) -> tuple[list[str], str | None, str | None]:
    """``(keys, locator, problem)`` of the text between ``[`` and ``]``."""
    parts = [p.strip() for p in re.split(r";|,(?=\s*@)", inner)]
    keys: list[str] = []
    locator: str | None = None
    for idx, part in enumerate(parts):
        if not part:
            return [], None, "empty"
        head, sep, rest = part.partition(",")
        head = head.strip()
        m = _KEY_CHARS.match(head)
        if m is None:
            return [], None, "key"
        key = m.group(1).rstrip(".:")
        if not CITEKEY_RE.match(key):
            return [], None, "key"
        keys.append(key)
        if sep:
            loc = " ".join(rest.split())
            if not loc or not locator_ok(loc):
                return [], None, "locator"
            if len(parts) > 1:
                return [], None, "locator_with_several"
            locator = loc
        if idx > 50:
            return [], None, "too_many"
    return keys, locator, None


def find_citations(text: str) -> list[CitationSpan]:
    """Every ``[@…]`` span of the code view of ``text`` (offsets valid in the original)."""
    stripped = code_view(text)
    spans: list[CitationSpan] = []
    for m in _SPAN_START.finditer(stripped):
        start = m.start()
        if start > 0 and stripped[start - 1] == "\\":
            continue
        close = stripped.find("]", start)
        newline = stripped.find("\n", start)
        if close < 0 or (0 <= newline < close):
            spans.append(CitationSpan(start, start + 2, problem="unclosed"))
            continue
        keys, locator, problem = _parse_span(stripped[start + 1 : close])
        spans.append(CitationSpan(start, close + 1, keys=keys, locator=locator, problem=problem))
    return spans


def _retraction_flags(entry: LibraryEntry) -> tuple[bool, bool]:
    codes = {issue.code for issue in (entry.verification.issues if entry.verification else [])}
    unknown = entry.retracted is None or IssueCode.RETRACTION_UNCHECKED in codes
    return unknown, IssueCode.EXPRESSION_OF_CONCERN in codes


def check_citations(sources: Iterable[tuple[str, str]], entries: Iterable[LibraryEntry]) -> CiteReport:
    """Run the gate over ``(file, text)`` pairs against the library entries."""
    library = {e.citekey: e for e in entries}
    report = CiteReport()
    warned: set[tuple[str, str]] = set()
    for file, text in sources:
        report.files.append(file)
        index = LineIndex.of(text)
        stripped = code_view(text)

        def add(
            offset: int,
            code: str,
            severity: Severity,
            *,
            key: str | None = None,
            token: str | None = None,
            index: LineIndex = index,
            file: str = file,
        ) -> None:
            line, col = index.position(offset)
            report.findings.append(
                CiteFinding(
                    file=file,
                    line=line,
                    column=col,
                    code=code,
                    severity=severity,
                    citekey=key,
                    token=token,  # type: ignore[arg-type]
                )
            )

        for span in find_citations(text):
            if span.problem is not None:
                add(
                    span.start,
                    "malformed_citation",
                    "error",
                    token=stripped[span.start : span.end][:60] or "[@",
                )
                continue
            for key in span.keys:
                if key not in report.cited:
                    report.cited.append(key)
                entry = library.get(key)
                if entry is None:
                    add(span.start, "unknown_citekey", "error", key=key)
                elif entry.retracted is True:
                    add(span.start, "retracted_citekey", "error", key=key)
                elif not entry.verified:
                    add(span.start, "unverified_citekey", "error", key=key)
                else:
                    if key not in report.bib_keys:
                        report.bib_keys.append(key)
                    unknown, concern = _retraction_flags(entry)
                    if unknown and (file, key) not in warned:
                        add(span.start, "retraction_unknown", "warning", key=key)
                    if concern and (file, key) not in warned:
                        add(span.start, "expression_of_concern", "warning", key=key)
                    warned.add((file, key))
        for offset, name in control_words(stripped):
            if _raw_cite(name):
                add(offset, "raw_cite_command", "error", token="\\" + name)
        for m in re.finditer(r"\\begin\s*\{thebibliography\}", stripped):
            add(m.start(), "raw_cite_command", "error", token="thebibliography")
        for offset, name in control_words(stripped):
            if name == "todo":
                add(offset, "todo", "todo", token="\\todo")
    report.findings.sort(key=lambda f: (f.file, f.line, f.column))
    return report


def convert_citations(text: str, cite_command: str) -> str:
    """``text`` with every well-formed ``[@…]`` span replaced by ``<cite_command>{keys}`` (same
    lines: a span never contains a line break). Malformed spans are left alone (the gate refuses
    them before a build)."""
    out: list[str] = []
    last = 0
    for span in find_citations(text):
        if span.problem is not None or not span.keys:
            continue
        out.append(text[last : span.start])
        # a ~ is the no-break space it is in LaTeX, not a character to print; without one the first blank becomes one
        locator = escape_latex((span.locator or "").replace("~", "\u00a0"))
        opt = f"[{locator if '~' in locator else locator.replace(' ', '~', 1)}]" if locator else ""
        out.append(f"{cite_command}{opt}{{{','.join(span.keys)}}}")
        last = span.end
    out.append(text[last:])
    return "".join(out)


#: No "@" anywhere: BibTeX starts an entry at every "@", also on a comment line.
BIB_HEADER = (
    "% library.bib - GENERATED by Orange for paper {pid}: exactly the verified library entries the paper\n"
    "% cites in its sections. Do not edit: rewritten by `orange paper cite-check` and every build.\n"
    "% Edit references/library.json (or use Orange) instead.\n"
)


# Preserve printable ASCII, including existing percent escapes, in URLs and DOIs printed by bibliography styles.
_URL_SAFE = "".join(chr(i) for i in range(32, 127))


def render_bib(paper_id: str, keys: Iterable[str], entries: Iterable[LibraryEntry]) -> str:
    """``library.bib`` of the cited citable entries, sorted by key (deterministic)."""
    wanted = set(keys)
    items = []
    for entry in sorted(entries, key=lambda e: e.citekey):
        if entry.citekey not in wanted or not entry.citable:
            continue
        item = entry.csl.copy()
        for name in ("URL", "DOI"):
            if value := item.get(name):
                item[name] = quote(str(value), safe=_URL_SAFE)
        items.append(item)
    header = BIB_HEADER.format(pid=paper_id)
    return render_bibtex(items, header=header) if items else header
