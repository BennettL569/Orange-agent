"""Deterministic checks of model-written section text (``docs/dev/WRITING.md`` part 2 §3).

Text a language model wrote is untrusted. Before it is saved as ``sections/<name>.tex`` the writing
job runs :func:`check_section` — the **same** checks the build runs on every body file, plus the
rules for model output:

* ``unsafe``: the strict LaTeX sanitizer (:func:`~orange_core.papers.sanitize.sanitize_text`:
  ``\\write18``, ``\\catcode``, ``\\csname`` …), no ``\\input`` / ``\\include`` of any file (a model never
  pulls other files into the paper), ``\\includegraphics`` only of the figures the job offered (they
  have valid provenance), no command that computes or prints a number from TeX state
  (``number_command``: :data:`~orange_core.papers.lint.NUMBER_COMMANDS`: ``\\the``, ``\\numexpr``,
  ``\\inteval``, ``\\setcounter``, ``\\char`` …, and every ``\\the<name>`` but ``\\theta``, ``\\therefore``,
  ``\\thead``: ``\\thefootnote`` prints a counter that ``\\footnotemark`` & co. advance as a side effect —
  lint-numbers cannot see a number that is not typed as digits), **no definition**
  (``macro_definition``: ``\\newcommand`` & co., environment definers, ``\\newcolumntype``,
  ``\\DeclareMathOperator`` … — every command starting with ``new`` / ``renew`` / ``provide`` /
  ``Declare`` / ``Define`` but ``\\newline``, ``\\newpage``, ``\\newtheorem`` and
  ``\\renewcommand{\\arraystretch}{<number>}`` —, the formats of references and marks: ``\\crefname``,
  ``\\labelformat``, ``\\markboth`` …: a macro prints digits far from where they are typed, so the lint
  could not see them glued together; the definitions the author already wrote in the file a model
  revises, :attr:`SectionContext.author_defs`, may be kept as they are, not added to), and a size limit;
* ``citation``: the citation gate (:func:`~orange_core.papers.cite.check_citations`): only ``[@key]``
  of verified, not retracted library entries; raw ``\\cite`` & co. and ``thebibliography`` are refused;
* ``number``: lint-numbers in strict mode (:func:`~orange_core.papers.lint.lint_text` with
  ``strict=True``: decimals lose the name and cross-reference exemptions, ``\\todo`` notes, list labels
  and the printed parts of column specifications are scanned, non-ASCII numerals and numbers glued
  together are reported): every number is an ``\\ov{}`` / ``\\ovn{}`` of a key of the paper's ledger
  values; ``\\orangeraw{}`` is the *author's* escape hatch and is refused in model output — except the
  ``\\orangeraw{…}`` spans the author already wrote in the file a model revises
  (:attr:`SectionContext.author_raw`), which a model may keep but not add to.

After at most one bounded repair call, :func:`neutralize` replaces whatever still fails with a visible
``\\todo{}``: an invalid citation becomes ``\\todo{citation needed}`` (its verified keys stay), an
unsourced number or unknown value key ``\\todo{number pending}`` (a model-written ``\\todo{…}`` that
contains one is replaced as a whole); any ``unsafe`` finding replaces the whole section with a
``\\todo{}`` (there is no safe partial repair of a ``\\catcode`` trick).
:func:`settle_section` runs the loop and guarantees that what it returns passes :func:`check_section`
— whatever the model wrote. All functions are pure.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel

from orange_core.literature.bibtex import escape_latex
from orange_core.literature.library import LibraryEntry
from orange_core.papers.cite import _raw_cite, check_citations, find_citations
from orange_core.papers.lint import NUMBER_COMMAND_PREFIXES, NUMBER_COMMANDS, lint_text
from orange_core.papers.sanitize import check_relative_path, sanitize_text
from orange_core.papers.texscan import LineIndex, code_view, control_words, read_group, skip_space
from orange_core.papers.values import PaperValue

__all__ = [
    "MAX_SECTION_CHARS",
    "SectionCheck",
    "SectionContext",
    "SectionIssue",
    "Todos",
    "check_section",
    "clean_model_text",
    "definition_spans",
    "issues_text",
    "neutralize",
    "raw_spans",
    "section_body",
    "settle_section",
]

#: Longest section body accepted from a model (characters).
MAX_SECTION_CHARS = 60_000
_FENCE_RE = re.compile(r"^\s*```[A-Za-z]*\s*\n(.*?)\n\s*```\s*$", re.DOTALL)
_LEADING_SECTION_RE = re.compile(r"\A\s*\\section\*?\s*\{[^{}\n]*\}(?:\s*\\label\{[^{}\n]*\})?[ \t]*\n?")
_LEADING_COMMENTS_RE = re.compile(r"\A(?:[ \t]*(?:%[^\n]*)?\n)*")
_TRAILING_DISCLOSURE_RE = re.compile(r"\n*\\orangedisclosure\s*\Z")

Group = Literal["unsafe", "citation", "number"]


class SectionIssue(BaseModel):
    code: str
    group: Group
    line: int = 1
    column: int = 1
    token: str | None = None
    key: str | None = None
    detail: str | None = None


@dataclass
class SectionContext:
    """What a section may use. ``file`` is paper-relative (``sections/method.tex``)."""

    file: str
    values: Mapping[str, PaperValue]
    library: list[LibraryEntry]
    environments: list[str] = field(default_factory=list)
    figures: set[str] = field(default_factory=set)
    author_raw: Counter[str] = field(default_factory=Counter)
    """``\\orangeraw{…}`` arguments the author wrote in the current file (:func:`raw_spans`): a model
    revising the file may keep them (as often as the author wrote them), never add others."""
    author_defs: Counter[str] = field(default_factory=Counter)
    """Definitions (``\\newcommand…`` & co.) the author wrote in the current file, as written
    (:func:`definition_spans`): a model revising the file may keep them unchanged, never add others."""

    @property
    def citable(self) -> set[str]:
        return {e.citekey for e in self.library if e.citable}


@dataclass(frozen=True)
class Todos:
    """The visible markers (already in the paper's language; plain text, escaped here)."""

    citation: str
    number: str
    unsafe: str

    def tex(self, which: str) -> str:
        text = escape_latex(" ".join(getattr(self, which).split()))
        return f"\\todo{{{text}}}"


@dataclass
class SectionCheck:
    text: str
    issues: list[SectionIssue]
    """Issues of the text as it came in (before :func:`neutralize`)."""
    neutralized: int = 0
    """Constructs replaced by a ``\\todo{}``."""
    replaced: bool = False
    """The whole text was replaced by a ``\\todo{}`` (an unsafe construct)."""


def clean_model_text(text: str) -> str:
    """Strip what models wrap around LaTeX: a Markdown code fence, ``\\r``, trailing spaces, and
    leading comment lines with a ``\\section{…}`` line (the job writes the header and the heading
    itself; a model that echoes them would duplicate both)."""
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    m = _FENCE_RE.match(body)
    if m:
        body = m.group(1)
    body = _LEADING_COMMENTS_RE.sub("", body, count=1)  # Orange's header comment, echoed
    body = _LEADING_SECTION_RE.sub("", body, count=1)
    lines = [line.rstrip() for line in body.split("\n")]
    return "\n".join(lines).strip("\n") + "\n"


def section_body(text: str) -> str:
    """The body of a section file the writing job wrote or the author edited: without the leading
    comment lines (Orange's header), the ``\\section{…}\\label{…}`` line and a trailing
    ``\\orangedisclosure`` (the job adds them again), for a model that revises it."""
    body = clean_model_text(text)
    return _TRAILING_DISCLOSURE_RE.sub("\n", body).rstrip("\n") + "\n" if body.strip() else ""


def raw_spans(text: str) -> Counter[str]:
    """The arguments of every ``\\orangeraw{…}`` in ``text`` (comments and verbatim text left out)."""
    out: Counter[str] = Counter()
    code = code_view(text)
    for offset, name in control_words(code):
        if name != "orangeraw":
            continue
        group = read_group(text, skip_space(text, offset + 1 + len(name)))
        if group is not None:
            out[group[0].strip()] += 1
    return out


#: Commands starting with "the" that print a symbol or word, not a counter (``\theta``).
_THE_WORDS = frozenset({"theta", "therefore", "thead"})
#: Commands that define commands, environments, column types, operators, lists, boxes … in model text
#: (prefixes; :func:`_definition`).
_DEFINER_PREFIXES = ("new", "renew", "provide", "Declare", "Define", "New", "Renew", "Provide")
_NOT_DEFINERS = frozenset({"newline", "newpage", "newtheorem"})
#: What references and page marks print (cleveref / varioref / hyperref formats, ``\markboth`` …).
_FORMAT_RE = re.compile(
    r"^(?:[A-Za-z]*ref[A-Za-z]*(?:name|names|format|alias)|labelformat|marks?|markboth|markright|leftmark|"
    r"rightmark|(?:top|first|bot|splitfirst|splitbot)marks?)$"
)
_ARRAYSTRETCH_RE = re.compile(
    r"\\renewcommand\s*(?:\{\s*\\arraystretch\s*\}|\\arraystretch)\s*\{\s*\d+(?:\.\d+)?\s*\}"
)


def _number_command(name: str) -> bool:
    """A command that prints a number from TeX state (:data:`NUMBER_COMMANDS`, a calculator, or a
    ``\\the<counter>``: ``\\thefootnote`` prints how often ``\\footnotemark`` was used)."""
    return (
        name in NUMBER_COMMANDS
        or name.startswith(NUMBER_COMMAND_PREFIXES)
        or (name.startswith("the") and name not in _THE_WORDS)
    )


def _definition(text: str, offset: int, name: str) -> bool:
    """``\\name`` at ``offset`` defines something (a command, an environment, a column type, the format
    of a reference or a mark): refused in model text. ``\\renewcommand{\\arraystretch}{1.2}`` sets a
    layout factor and is allowed."""
    if _FORMAT_RE.match(name):
        return True
    if not name.startswith(_DEFINER_PREFIXES) or name in _NOT_DEFINERS:
        return False
    return not (name == "renewcommand" and _ARRAYSTRETCH_RE.match(text, offset))


def _definition_text(text: str, offset: int, name: str) -> str:
    """The definition at ``offset`` as written (white space normalized): the command, an unbraced
    name and up to five ``{…}`` / ``[…]`` arguments (``\\newcommand{\\x}[1][a]{…}``,
    ``\\newenvironment{x}{…}{…}``)."""
    i = offset + 1 + len(name)
    if i < len(text) and text[i] == "*":
        i += 1
    j = skip_space(text, i)
    m = re.compile(r"\\[A-Za-z]+").match(text, j)
    if m is not None:  # \newcommand\x{…}
        i = m.end()
    for _ in range(5):
        j = skip_space(text, i)
        if j >= len(text) or text[j] not in "[{":
            break
        group = read_group(text, j, text[j])
        if group is None:
            break
        i = group[1]
    return " ".join(text[offset:i].split())


def definition_spans(text: str) -> Counter[str]:
    """Every definition in ``text`` that model text may not add (:func:`_definition`), as written."""
    out: Counter[str] = Counter()
    for offset, name in control_words(text):
        if _definition(text, offset, name):
            out[_definition_text(text, offset, name)] += 1
    return out


def _graphics(text: str) -> list[tuple[int, str | None]]:
    """``(offset, path or None)`` of every ``\\includegraphics`` (path ``None``: unbraced)."""
    out: list[tuple[int, str | None]] = []
    for offset, name in control_words(text):
        if name != "includegraphics":
            continue
        i = skip_space(text, offset + 1 + len(name))
        if i < len(text) and text[i] == "*":
            i = skip_space(text, i + 1)
        if i < len(text) and text[i] == "[":
            opt = read_group(text, i, "[")
            i = skip_space(text, opt[1]) if opt else i
        group = read_group(text, i)
        out.append((offset, group[0].strip() if group else None))
    return out


def check_section(text: str, ctx: SectionContext) -> list[SectionIssue]:
    """Every problem of ``text`` as section body (see the module docstring); empty when it may be saved."""
    issues: list[SectionIssue] = []
    index = LineIndex.of(text)

    def at(offset: int) -> tuple[int, int]:
        return index.position(min(max(offset, 0), max(len(text) - 1, 0)))

    if len(text) > MAX_SECTION_CHARS:
        issues.append(SectionIssue(code="too_long", group="unsafe", detail=str(len(text))))
        return issues
    author_defs = Counter(ctx.author_defs)
    for f in sanitize_text(text, file=ctx.file, mode="strict", environments=ctx.environments, defined=set()):
        issues.append(
            SectionIssue(
                code=f.code, group="unsafe", line=f.line, column=f.column, token=f.token, detail=f.detail
            )
        )
    for offset, name in control_words(text):
        if name in ("input", "include", "includeonly"):
            line, col = at(offset)
            issues.append(
                SectionIssue(code="input_forbidden", group="unsafe", line=line, column=col, token="\\" + name)
            )
        elif _number_command(name):
            line, col = at(offset)
            issues.append(
                SectionIssue(code="number_command", group="unsafe", line=line, column=col, token="\\" + name)
            )
        elif _definition(text, offset, name):
            written = _definition_text(text, offset, name)
            if author_defs[written] > 0:
                author_defs[written] -= 1  # the author's own definition, kept by the model
                continue
            line, col = at(offset)
            issues.append(
                SectionIssue(code="macro_definition", group="unsafe", line=line, column=col, token="\\" + name)
            )
    for offset, path in _graphics(text):
        if path is None or check_relative_path(path) is not None or path not in ctx.figures:
            line, col = at(offset)
            issues.append(
                SectionIssue(
                    code="figure_not_allowed", group="unsafe", line=line, column=col, token="\\includegraphics",
                    detail=(path or "")[:120],
                )
            )  # fmt: skip
    cite = check_citations([(ctx.file, text)], ctx.library)
    for f in cite.findings:
        if f.severity != "error":
            continue
        group: Group = "unsafe" if f.token == "thebibliography" else "citation"
        issues.append(
            SectionIssue(code=f.code, group=group, line=f.line, column=f.column, token=f.token, key=f.citekey)
        )
    lint = lint_text(text, file=ctx.file, values=ctx.values, strict=True)
    for f in lint.findings:
        issues.append(
            SectionIssue(
                code=f.code, group="number", line=f.line, column=f.column, token=f.number, key=f.key,
                detail=f.context,
            )
        )  # fmt: skip
    code = code_view(text)
    allowed = Counter(ctx.author_raw)
    for offset, name in control_words(code):
        if name == "orangeraw":
            group = read_group(text, skip_space(text, offset + 1 + len(name)))
            arg = group[0].strip() if group else None
            if arg is not None and allowed[arg] > 0:
                allowed[arg] -= 1  # the author's own hand-asserted number, kept by the model
                continue
            line, col = at(offset)
            issues.append(
                SectionIssue(code="raw_number", group="number", line=line, column=col, token="\\orangeraw")
            )
    issues.sort(key=lambda i: (i.line, i.column, i.code))
    return issues


def issues_text(issues: Iterable[SectionIssue], limit: int = 40) -> str:
    """The issues as plain lines for a repair prompt (codes and positions; no file paths)."""
    lines = []
    for i, issue in enumerate(issues):
        if i >= limit:
            lines.append("- … more issues of the same kinds")
            break
        extra = ", ".join(
            f"{k}={v}" for k, v in (("token", issue.token), ("key", issue.key), ("detail", issue.detail)) if v
        )
        lines.append(
            f"- line {issue.line}, column {issue.column}: {issue.code}" + (f" ({extra})" if extra else "")
        )
    return "\n".join(lines) or "none"


def _macro_span(text: str, offset: int, name: str) -> int:
    """End of ``\\name`` with its optional ``[…]`` and braced arguments (up to two)."""
    i = offset + 1 + len(name)
    j = skip_space(text, i, newlines=False)
    if j < len(text) and text[j] == "*":
        i = j = j + 1
    for _ in range(3):
        j = skip_space(text, i, newlines=False)
        if j < len(text) and text[j] in "[{":
            group = read_group(text, j, text[j])
            if group is None:
                break
            i = group[1]
        else:
            break
    return i


def neutralize(
    text: str, issues: list[SectionIssue], ctx: SectionContext, todos: Todos
) -> tuple[str, int, bool]:
    """``(text, replaced constructs, whole text replaced)``: every failing citation, raw citation
    command, unknown value key, ``\\orangeraw`` and unsourced number replaced by a ``\\todo{}``; an
    unsafe finding replaces the whole text."""
    if any(i.group == "unsafe" for i in issues):
        return todos.tex("unsafe") + "\n", 1, True
    citable = ctx.citable
    spans: list[tuple[int, int, str]] = []
    for span in find_citations(text):
        if span.problem is not None:
            spans.append((span.start, span.end, todos.tex("citation")))
            continue
        bad = [k for k in span.keys if k not in citable]
        if bad:
            good = [k for k in span.keys if k in citable]
            keep = ("[@" + "; @".join(good) + "]") if good else ""
            spans.append((span.start, span.end, keep + todos.tex("citation")))
    code = code_view(text)
    allowed = Counter(ctx.author_raw)
    notes: list[tuple[int, int]] = []  # the model's own \todo{…} notes
    for offset, name in control_words(code):
        if _raw_cite(name):
            spans.append((offset, _macro_span(text, offset, name), todos.tex("citation")))
        elif name in ("ov", "ovn"):
            j = skip_space(text, offset + 1 + len(name))
            group = read_group(text, j)
            key = group[0].strip() if group else None
            if key is None or key not in ctx.values:
                end = group[1] if group else offset + 1 + len(name)
                spans.append((offset, end, todos.tex("number")))
        elif name == "orangeraw":
            group = read_group(text, skip_space(text, offset + 1 + len(name)))
            arg = group[0].strip() if group else None
            if arg is not None and allowed[arg] > 0:
                allowed[arg] -= 1
                continue
            spans.append((offset, _macro_span(text, offset, name), todos.tex("number")))
        elif name == "todo":
            notes.append((offset, _macro_span(text, offset, name)))
    index = LineIndex.of(text)
    for issue in issues:
        if issue.group != "number":
            continue
        start = index.starts[issue.line - 1] + issue.column - 1
        note = next(((a, b) for a, b in notes if a <= start < b), None)
        if note is not None:  # a number or value key inside a model-written note: the whole note goes
            spans.append((note[0], note[1], todos.tex("number")))
            continue
        if issue.code == "unsourced_number" and issue.token:
            if text[start : start + len(issue.token)] == issue.token:
                spans.append((start, start + len(issue.token), todos.tex("number")))
    spans.sort(key=lambda s: (s[0], -s[1]))
    chosen: list[tuple[int, int, str]] = []
    for span in spans:
        if chosen and span[0] < chosen[-1][1]:
            continue  # inside an earlier replacement
        chosen.append(span)
    out = text
    for start, end, repl in reversed(chosen):
        out = out[:start] + repl + out[end:]
    return out, len(chosen), False


def settle_section(text: str, ctx: SectionContext, todos: Todos) -> SectionCheck:
    """Check ``text`` and neutralize what fails until it passes (at most three rounds; then the
    whole text is replaced). The returned text always passes :func:`check_section`."""
    first = check_section(text, ctx)
    result = SectionCheck(text=text, issues=first)
    current, issues = text, first
    for _ in range(3):
        if not issues:
            result.text = current
            return result
        current, count, whole = neutralize(current, issues, ctx, todos)
        result.neutralized += count
        result.replaced = result.replaced or whole
        issues = check_section(current, ctx)
    if issues:
        current, result.replaced = todos.tex("unsafe") + "\n", True
    result.text = current
    return result
