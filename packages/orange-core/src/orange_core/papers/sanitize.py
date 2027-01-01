"""LaTeX source sanitizer, run before every build (``docs/dev/WRITING.md`` §6).

Section text will be written by language models, so it is treated as untrusted input. The build
runs TeX without shell escape and with ``openout_any=p``, but **TeX Live 2026 made ``openin_any`` a
no-op** (``texmf.cnf``: "as of 2026, openin_any no longer has any effect"): TeX can read any file the
user can read and typeset it into the PDF. Two barriers stand against that: this sanitizer, which
refuses section text that could reach files or build commands from strings, and the recorder check
after every TeX pass (:mod:`~orange_core.papers.recorder`), which fails the build when TeX read or
wrote anything outside ``build/`` and the TeX trees, whatever the source looked like.

**Strict mode** (section files and every file they ``\\input``). Names are read as TeX reads them in
the document body: letters only, ``@`` is not a letter. It refuses

* control words that read or write files, run code or talk to the PDF / engine directly
  (``\\write``, ``\\immediate``, ``\\openout``, ``\\openin``, ``\\read``, ``\\directlua``, ``\\special``,
  ``\\font`` …: :data:`FORBIDDEN_STRICT`), any control word whose name contains one of
  :data:`FORBIDDEN_SUBSTRINGS` (``input``, ``include``, ``file``, ``write``, ``shell``, ``lua``,
  ``special``, ``import``, ``string``, ``escape`` …) or starts with one of :data:`FORBIDDEN_PREFIXES`
  (``pdf``, ``XeTeX``, ``every``), so commands of packages and engine primitives not listed here are
  caught too — except ``\\input``, ``\\include`` and ``\\includegraphics`` with a safe path (below);
* everything that changes how TeX reads its input or builds names or text that TeX would read again:
  ``\\catcode`` and the other code tables, ``^^`` notation (``^^5c`` is a backslash), ``\\csname`` /
  ``\\ifcsname`` / ``\\UseName`` and friends, ``\\scantokens``, ``\\makeatletter``, ``\\ExplSyntaxOn``,
  ``\\string`` / ``\\detokenize`` / ``\\meaning`` / ``\\pdfunescapehex`` / ``\\Uchar`` (they spell a
  backslash that becomes a command when ``.aux`` / ``.toc`` is read back), ``\\addtocontents``,
  ``\\addcontentsline``, ``\\lowercase``, ``\\uppercase``, and every control sequence with ``@``
  (``\\@`` followed by letters is a new name once ``.aux`` is read with ``@`` as a letter);
* TeX primitive definitions (``\\def``, ``\\let``, ``\\global`` …) and package / font / preamble
  commands (``\\usepackage``, ``\\documentclass``, ``\\setmainfont``, ``\\pagenumbering`` …);
  ``\\newcommand`` and friends are allowed but may not redefine Orange's macros (``\\ov``, ``\\ovn``,
  ``\\orangeraw``, ``\\orangedisclosure``, ``\\todo``), the path, link and environment commands, or any
  refused command, and the defined name must be a literal control word (not ``#1``);
* environments: ``\\begin{…}`` / ``\\end{…}`` must name the environment literally (``[A-Za-z]+``,
  optionally ``*``) — LaTeX runs ``\\csname <name>\\endcsname``, so ``\\begin{input}`` would be
  ``\\input`` — and the name must be one of :data:`BODY_ENVIRONMENTS`, one the template lists
  (``template.toml`` ``environments``) or one the body defines with ``\\newenvironment`` /
  ``\\newtheorem``; ``filecontents``, ``luacode``, ``thebibliography``, ``document`` … are refused by name;
* bibliography commands (``\\bibliography``, ``\\addbibresource``, ``\\nocite`` …), PDF forms and actions
  (``\\hypersetup``, ``\\Acrobatmenu``, ``\\TextField`` …), ``\\graphicspath``, ``\\DeclareGraphicsRule``;
* links (``\\href``, ``\\url``, the four-argument ``\\hyperref``, ``\\hyperimage``, ``\\hyperbaseurl``)
  whose target is not braced, contains a control word or a macro parameter (``#1``), or is not
  ``http(s)://``, ``mailto:`` or ``#anchor`` (``\\href{run:…}`` launches programs);
* control characters.

Paths of ``\\input{…}``, ``\\include{…}`` and ``\\includegraphics[…]{…}`` must be braced, relative, made of
``A-Z a-z 0-9 _ . / -``, without ``..``, empty or hidden segments, and must resolve (real path, links
followed) inside the paper folder — figures may also come from the workspace's ``results/figures/``
(``figures/<name>``). Inputs must be ``.tex`` files and are checked recursively (depth ≤ 8, no cycles);
figures must be ``.pdf``, ``.png``, ``.jpg`` or ``.jpeg``.

A section file or an ``\\input`` file that is a link — even one to another file of the paper — is
refused (``file_link``), as the writing job, the reviser and the section view refuse it
(:mod:`~orange_core.papers.files`, ``papers.file_link``): every TeX source is read through
:func:`~orange_core.papers.files.read_bytes` (``O_NOFOLLOW``, a regular file only).

Refused tokens, environments, links and path syntax are checked on the **raw text**, comments and
verbatim text included (a refused word in a comment costs the author an edit; missing a real one
would cost more, and the scanner's idea of what is a comment could differ from TeX's). Only what
needs files — following ``\\input``, finding figures — uses the code view of
:func:`~orange_core.papers.texscan.code_view`. :class:`SanitizeReport` keeps the exact text of every
checked file: the build uses those texts, never a second read (no time-of-check / time-of-use gap).

**Template mode** (template ``main.tex``, ``.sty``, ``.cls``) is a lint, not a barrier: templates are
code the user installs. It refuses shell escape (``\\write18``), Lua, ``\\openin`` / ``\\read``, PDF file
inclusion primitives and unsafe paths in ``\\input`` / ``\\include`` / ``\\includegraphics`` /
``\\InputIfFileExists`` / ``\\IfFileExists`` / ``\\graphicspath``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from orange_core.papers import files as paper_files
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.texscan import (
    LineIndex,
    code_view,
    control_words,
    read_group,
    skip_space,
    strip_comments,
)

__all__ = [
    "BODY_ENVIRONMENTS",
    "FIGURE_EXTENSIONS",
    "FORBIDDEN_PREFIXES",
    "FORBIDDEN_STRICT",
    "FORBIDDEN_SUBSTRINGS",
    "MAX_INPUT_DEPTH",
    "MAX_SOURCE_BYTES",
    "SanitizeReport",
    "SourceFinding",
    "check_environment_name",
    "check_relative_path",
    "sanitize_paper",
    "sanitize_template_files",
    "sanitize_text",
]

MAX_INPUT_DEPTH = 8
MAX_SOURCE_BYTES = 2 * 1024 * 1024
FIGURE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg")
_PATH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
_LINK_OK_RE = re.compile(r"^(?:https?://|mailto:|#)", re.IGNORECASE)
_ENV_NAME_RE = re.compile(r"^[A-Za-z]+\*?$")

FORBIDDEN_STRICT: frozenset[str] = frozenset(
    {
        # file access and writes
        "read", "readline", "openin", "openout", "closein", "closeout", "write", "immediate",
        "newwrite", "newread", "includeonly", "InputIfFileExists", "IfFileExists",
        # code execution, engine and PDF internals
        "directlua", "latelua", "luaexec", "luadirect", "ShellEscape", "DelayedShellEscape",
        "special", "primitive", "outer", "dump", "Uchar", "Ucharcat",
        "tracinglostchars",  # setting it to zero would hide lost characters
        # input reading, catcodes and names or text built from strings
        "catcode", "lccode", "uccode", "sfcode", "mathcode", "delcode", "csname", "endcsname",
        "ifcsname", "scantokens", "scantextokens", "endlinechar", "newlinechar", "escapechar",
        "makeatletter", "makeatother", "ExplSyntaxOn", "ExplSyntaxOff", "UseName", "csuse", "csdef",
        "csgdef", "csedef", "csxdef", "cslet", "csletcs", "letcs", "csundef", "ExpandArgs",
        "NewCommandCopy", "RenewCommandCopy", "DeclareCommandCopy", "string", "detokenize", "meaning",
        "lowercase", "uppercase", "addtocontents", "addcontentsline",
        # primitive definitions (\newcommand & co. are allowed and checked)
        "def", "gdef", "edef", "xdef", "let", "futurelet", "global", "chardef", "mathchardef",
        "countdef", "dimendef", "skipdef", "muskipdef", "toksdef", "font",
        # packages, classes, fonts, page numbering, preamble
        "usepackage", "RequirePackage", "documentclass", "LoadClass", "LoadClassWithOptions",
        "PassOptionsToPackage", "PassOptionsToClass", "setmainfont", "setsansfont", "setmonofont",
        "newfontfamily", "newfontface", "setCJKmainfont", "setCJKsansfont", "setCJKmonofont",
        "setCJKfamilyfont", "newCJKfontfamily", "CJKfontspec", "fontspec", "addfontfeature",
        "addfontfeatures", "DocumentMetadata", "fontencoding", "usefont", "pagenumbering",
        # graphics search paths and conversion rules, PDF forms and actions
        "graphicspath", "DeclareGraphicsRule", "DeclareGraphicsExtensions", "hypersetup",
        "Acrobatmenu", "TextField", "CheckBox", "ChoiceMenu", "PushButton", "Submit", "Reset", "Form",
        # bibliography (the template prints it; cite only as [@citekey])
        "bibliography", "bibliographystyle", "addbibresource", "addglobalbib", "addsectionbib",
        "printbibliography", "nocite", "bibitem", "CJKbibliography",
        # CJK.sty file-reading, hook, encoding, and csname-defining commands (legitimate ctex/xeCJK
        # body commands such as \CJKfamily and \CJKglue stay allowed)
        "CJKcaption", "CJKaddEncHook", "CJKfontenc", "CJKenc", "CJKencfamily", "CJKencshape",
        "CJKshape", "CJKchar", "CJKhdef", "CJKhlet", "CJKvdef", "CJKvlet", "CJKverbatim",
        "CJKtilde", "standardtilde",
        # LaTeX2e hook manipulation (could remove orange-cjk hooks or patch \CJKsymbol)
        "AddToHook", "AddToHookNext", "RemoveFromHook", "DeclareHookRule",
        "ActivateGenericHook", "DisableGenericHook", "ClearHookCode", "SetHookCode",
        # Orange's page marks (layout.PAGE_MARKS): a mark in a section would falsify the page count
        "orangemark", "orangepart",
        # package commands that read files
        "pgfimage", "pgfdeclareimage", "pgfplotstableread", "DTLloaddb", "DTLloadrawdb", "csvreader",
        "csvautotabular", "csvautobooktabular", "externaldocument", "loadglsentries", "tikzexternalize",
    }
)  # fmt: skip
#: Any control word whose (case-folded) name contains one of these is refused (except :data:`_ALLOWED`).
FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "input", "include", "file", "write", "openin", "openout", "shell", "lua", "special", "csname",
    "catcode", "lccode", "uccode", "sfcode", "mathcode", "delcode", "import", "catchfile",
    "verbatimout", "string", "detokenize", "meaning", "escape", "uchar", "scant",
)  # fmt: skip
#: Any control word whose name starts with one of these (case-folded) is refused: engine primitives
#: (``\pdfunescapehex``, ``\pdfmatch``, ``\XeTeXpicfile``) and the ``\every…`` token lists.
FORBIDDEN_PREFIXES: tuple[str, ...] = ("pdf", "xetex", "every")
_PATH_COMMANDS = frozenset({"input", "include", "includegraphics"})
#: Harmless commands whose names contain a refused substring or prefix.
_ALLOWED = frozenset(
    {"LuaTeX", "LuaLaTeX", "XeTeX", "XeLaTeX", "specialrule", "texorpdfstring"} | _PATH_COMMANDS
)
_DEFINERS = frozenset(
    {
        "newcommand", "renewcommand", "providecommand", "DeclareRobustCommand", "NewDocumentCommand",
        "RenewDocumentCommand", "ProvideDocumentCommand", "DeclareDocumentCommand",
        "NewExpandableDocumentCommand", "RenewExpandableDocumentCommand",
        "ProvideExpandableDocumentCommand", "DeclareExpandableDocumentCommand",
    }
)  # fmt: skip
#: Environment definers that add a new name (LaTeX itself refuses a name that already exists).
_ENV_NEW = frozenset({"newenvironment", "NewDocumentEnvironment", "newtheorem"})
#: Environment definers that change an existing environment (only allowed environments).
_ENV_RENEW = frozenset(
    {
        "renewenvironment",
        "RenewDocumentEnvironment",
        "ProvideDocumentEnvironment",
        "DeclareDocumentEnvironment",
    }
)
#: Orange's macros: never redefined in section text.
PROTECTED_MACROS = frozenset({"ov", "ovn", "orangeraw", "orangedisclosure", "orangedisclosuretext", "todo"})
#: Commands whose meaning the checks rely on: never redefined in section text either.
_NO_REDEFINE = PROTECTED_MACROS | frozenset(
    {
        "begin", "end", "input", "include", "includegraphics", "href", "url", "nolinkurl", "path",
        "hyperref", "hyperimage", "hyperbaseurl", "verb", "label", "ref", "protect",
        # CJK preamble and CJK.sty / UTF8.chr character-printing and error-reporting macros
        "CJKsymbol", "CJKpunctsymbol", "CJKsymbols", "CJKbold", "CJKnormal", "CJKboldshift",
        "CJKtemp", "Unicode", "CJKCJKchar", "CJKhangulchar", "CJKlatinchar", "CJKhwkatakana",
        "CJKnohwkatakana", "CJKspace", "CJKnospace", "CJKkern", "CJKindent", "CJKtolerance",
        "CJKhook", "CJKuppercase", "CJKfamily",
        "PackageError", "ClassError", "GenericError", "errmessage",
        "fontfamily", "selectfont", "symbol", "char",
        "ifmmode", "iffontchar", "ifnum", "ifx", "ifdefined", "else", "fi", "numexpr", "number",
        "relax", "advance", "multiply", "divide", "the", "expandafter",
    }
)  # fmt: skip
_FORBIDDEN_ENVS = frozenset(
    {"filecontents", "filecontents*", "luacode", "luacode*", "luadirect", "VerbatimOut", "verbatimwrite",
     "thebibliography", "document"}
)  # fmt: skip
_FORBIDDEN_ENV_SUBSTRINGS = ("file", "write", "lua", "shell")
#: Environments section text may use without defining them: the LaTeX kernel, amsmath, common
#: theorem-like names and common package environments (one the template does not define is a TeX
#: error, not a risk). A template adds its own in ``template.toml`` ``environments``.
BODY_ENVIRONMENTS: frozenset[str] = frozenset(
    {
        # LaTeX kernel
        "abstract", "array", "center", "description", "displaymath", "enumerate", "eqnarray",
        "eqnarray*", "equation", "figure", "figure*", "flushleft", "flushright", "itemize", "list",
        "math", "minipage", "quotation", "quote", "tabbing", "table", "table*", "tabular", "tabular*",
        "trivlist", "verbatim", "verbatim*", "verse", "sloppypar", "samepage", "raggedright",
        "raggedleft", "centering", "tiny", "scriptsize", "footnotesize", "small", "normalsize", "large",
        "Large", "LARGE", "huge", "Huge",
        # amsmath
        "align", "align*", "alignat", "alignat*", "aligned", "alignedat", "bmatrix", "Bmatrix", "cases",
        "equation*", "flalign", "flalign*", "gather", "gather*", "gathered", "matrix", "multline",
        "multline*", "pmatrix", "smallmatrix", "split", "subequations", "subarray", "vmatrix", "Vmatrix",
        # theorem-like environments (defined by \newtheorem or the template)
        "theorem", "lemma", "corollary", "proposition", "definition", "remark", "example", "assumption",
        "conjecture", "claim", "proof", "observation", "fact", "hypothesis", "problem", "notation",
        # common package environments (defined only when the template loads the package)
        "algorithm", "algorithmic", "subfigure", "subtable", "wrapfigure", "tabularx", "longtable",
        "threeparttable", "tablenotes", "multicols", "multicols*",
    }
)  # fmt: skip
_LINK_COMMANDS = frozenset({"href", "url", "hyperref", "hyperimage", "hyperbaseurl"})

TEMPLATE_FORBIDDEN: frozenset[str] = frozenset(
    {
        "ShellEscape", "DelayedShellEscape", "directlua", "latelua", "luaexec", "luadirect", "openin",
        "read", "readline", "pdffiledump", "pdfmdfivesum", "XeTeXpicfile", "XeTeXpdffile", "pdfximage",
        "special",
    }
)  # fmt: skip
_TEMPLATE_PATH_COMMANDS = frozenset(
    {"input", "include", "includegraphics", "InputIfFileExists", "IfFileExists", "graphicspath"}
)
_WRITE18_RE = re.compile(r"\\write\s*1\s*8|\\write\s*-?\s*\d{2,}")

FindingCode = Literal[
    "forbidden_command",
    "forbidden_environment",
    "environment_not_allowed",
    "environment_name_invalid",
    "caret_notation",
    "control_character",
    "redefines_protected",
    "unsafe_path",
    "path_outside_paper",
    "input_missing",
    "input_without_braces",
    "input_depth",
    "figure_missing",
    "unsafe_link",
    "file_too_large",
    "not_utf8",
    "file_link",
]


_Add = Callable[[int, FindingCode, str | None, str | None], None]


class SourceFinding(BaseModel):
    """One refused construct. ``file`` is relative to the paper folder."""

    file: str
    line: int
    column: int
    code: FindingCode
    token: str | None = None
    detail: str | None = None


@dataclass
class SanitizeReport:
    findings: list[SourceFinding] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    """Every checked ``.tex`` file (relative to the paper folder), sections first."""
    texts: dict[str, str] = field(default_factory=dict)
    """The exact text of every checked file (what was checked is what the build uses)."""
    graphics: dict[str, Path] = field(default_factory=dict)
    """``\\includegraphics`` path as written → the real file (paper folder or ``results/figures``)."""

    @property
    def ok(self) -> bool:
        return not self.findings


def check_relative_path(raw: str) -> str | None:
    """Why ``raw`` is not a safe relative path (``empty``, ``too_long``, ``absolute``, ``characters``,
    ``parent``, ``hidden``), or ``None``."""
    path = raw.strip()
    if not path:
        return "empty"
    if len(path) > 200:
        return "too_long"
    if path.startswith(("/", "~", "\\")) or re.match(r"^[A-Za-z]:", path):
        return "absolute"
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "parent"
    if any(part.startswith(".") for part in parts):
        return "hidden"
    if not _PATH_RE.match(path):
        return "characters"
    return None


def _forbidden(name: str) -> bool:
    if name in _ALLOWED:
        return False
    if name in FORBIDDEN_STRICT:
        return True
    folded = name.casefold()
    return folded.startswith(FORBIDDEN_PREFIXES) or any(s in folded for s in FORBIDDEN_SUBSTRINGS)


def _env_forbidden(name: str) -> bool:
    folded = name.casefold()
    bare = name.rstrip("*")
    return (
        name in _FORBIDDEN_ENVS
        or any(s in folded for s in _FORBIDDEN_ENV_SUBSTRINGS)
        or _forbidden(bare)
        or _forbidden("end" + bare)
    )


def check_environment_name(name: str) -> str | None:
    """Why ``name`` cannot be an environment of section text or a template (``invalid``,
    ``forbidden``), or ``None``."""
    if not _ENV_NAME_RE.match(name):
        return "invalid"
    if _env_forbidden(name):
        return "forbidden"
    return None


def _literal_name(text: str, i: int) -> tuple[str | None, int]:
    """The braced literal environment name at ``i`` (after spaces): ``(name or None, end)``."""
    k = skip_space(text, i)
    group = read_group(text, k)
    if group is None:
        return None, k
    inner = group[0].strip()
    return (inner if _ENV_NAME_RE.match(inner) else None), group[1]


def _env_definitions(text: str) -> tuple[set[str], list[tuple[int, str, str | None]]]:
    """Environment names ``text`` defines with a new-form definer, and every environment definition
    ``(offset, definer, name or None)``."""
    new: set[str] = set()
    defs: list[tuple[int, str, str | None]] = []
    for offset, name in control_words(text):
        if name not in _ENV_NEW and name not in _ENV_RENEW:
            continue
        i = offset + 1 + len(name)
        if i < len(text) and text[i] == "*":  # \newtheorem*
            i += 1
        env, _ = _literal_name(text, i)
        defs.append((offset, name, env))
        if env is not None and name in _ENV_NEW and check_environment_name(env) is None:
            new.add(env)
    return new, defs


def sanitize_text(
    text: str,
    *,
    file: str,
    mode: Literal["strict", "template"] = "strict",
    environments: Iterable[str] = (),
    defined: set[str] | None = None,
) -> list[SourceFinding]:
    """Token-level checks of one source (no path resolution; see :func:`sanitize_paper`).

    ``environments``: extra environments the template defines; ``defined``: environments earlier
    body files defined (extended with this file's definitions)."""
    index = LineIndex.of(text)
    found: list[SourceFinding] = []

    def add(offset: int, code: FindingCode, token: str | None = None, detail: str | None = None) -> None:
        line, col = index.position(offset)
        found.append(SourceFinding(file=file, line=line, column=col, code=code, token=token, detail=detail))

    for m in re.finditer(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
        add(m.start(), "control_character", detail=f"U+{ord(m.group(0)):04X}")
    if mode == "template":
        for offset, name in control_words(text, at_letter=True):
            if name in TEMPLATE_FORBIDDEN:
                add(offset, "forbidden_command", token="\\" + name)
        for m in _WRITE18_RE.finditer(text):
            add(m.start(), "forbidden_command", token="\\write18")
        return found
    for m in re.finditer(r"\^\^", text):
        add(m.start(), "caret_notation", token="^^")
    for offset, name in control_words(text, at_letter=True):
        if "@" in name:  # \@, \x@y: never names in section text, but names once .aux is read back
            add(offset, "forbidden_command", token="\\" + name)
    new_envs, env_defs = _env_definitions(text)
    known = defined if defined is not None else set()
    allowed = BODY_ENVIRONMENTS | frozenset(environments) | known | new_envs
    for offset, name in control_words(text):
        if _forbidden(name):
            add(offset, "forbidden_command", token="\\" + name)
        elif name in _DEFINERS:
            target = _defined_name(text, offset + 1 + len(name))
            if target is None:  # not a literal \name (\renewcommand{#1} inside a macro)
                add(offset, "redefines_protected", token="\\" + name, detail="not_literal")
            elif target in _NO_REDEFINE or _forbidden(target):
                add(offset, "redefines_protected", token="\\" + target)
        elif name in ("begin", "end"):
            env, _ = _literal_name(text, offset + 1 + len(name))
            if env is None:
                add(offset, "environment_name_invalid", token="\\" + name)
            elif _env_forbidden(env):
                add(offset, "forbidden_environment", token=env)
            elif env not in allowed:
                add(offset, "environment_not_allowed", token=env)
        elif name in _LINK_COMMANDS:
            _check_link(text, offset, name, add)
    for offset, definer, env in env_defs:
        if env is None:
            add(offset, "environment_name_invalid", token="\\" + definer)
        elif _env_forbidden(env):
            add(offset, "forbidden_environment", token=env)
        elif definer in _ENV_RENEW and env not in allowed:
            add(offset, "environment_not_allowed", token=env)
    known.update(new_envs)
    return found


def _check_link(text: str, offset: int, name: str, report: _Add) -> None:
    """``\\href[…]{url}{…}``, ``\\url{url}``, ``\\hyperref{url}{…}{…}{…}``, ``\\hyperimage{url}{…}``,
    ``\\hyperbaseurl{url}``: braced, no control word, an allowed scheme."""
    i = skip_space(text, offset + 1 + len(name))
    if name == "hyperref" and (i >= len(text) or text[i] != "{"):
        return  # \hyperref[label]{text}: an internal link
    if name == "href" and i < len(text) and text[i] == "[":
        opt = read_group(text, i, "[")
        i = skip_space(text, opt[1]) if opt else i
    group = read_group(text, i)
    if group is None:
        report(offset, "unsafe_link", "\\" + name, "not_braced")
        return
    target = group[0].strip()
    if re.search(r"\\[A-Za-z@]", target):
        report(offset, "unsafe_link", "\\" + name, "control_sequence")
    elif re.search(r"#+\d", target):  # a macro parameter: \href{#1} would link whatever \x{…} gets
        report(offset, "unsafe_link", "\\" + name, "parameter")
    elif not _LINK_OK_RE.match(target):
        report(offset, "unsafe_link", "\\" + name, target[:80])


def _defined_name(text: str, i: int) -> str | None:
    """Name defined by ``\\newcommand{\\x}`` / ``\\newcommand\\x``; ``None`` when the target is no
    literal control word (a macro parameter, a group of several tokens …)."""
    i = skip_space(text, i)
    if i < len(text) and text[i] == "*":
        i = skip_space(text, i + 1)
    if i < len(text) and text[i] == "{":
        group = read_group(text, i)
        if group is None:
            return None
        m = re.fullmatch(r"\\([A-Za-z]+)", group[0].strip())
        return m.group(1) if m else None
    m = re.compile(r"\\([A-Za-z]+)(?![A-Za-z@])").match(text, i)
    return m.group(1) if m else None


# ============================================================================================
# files and paths
# ============================================================================================


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _read_source(path: Path) -> str | None:
    return _decode_source(path.read_bytes())


def _decode_source(data: bytes) -> str | None:
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("too_large")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def sanitize_paper(
    paper_dir: Path,
    files: Iterable[str],
    *,
    figures_dir: Path | None = None,
    exclude_dirs: Iterable[str] = ("build",),
    environments: Iterable[str] = (),
) -> SanitizeReport:
    """Check the section files ``files`` (relative to ``paper_dir``) and everything they ``\\input``.

    ``figures_dir`` is the workspace's ``results/figures`` (figures written ``figures/<name>`` may
    come from there when the paper folder has no such file); ``environments`` are the extra body
    environments of the template."""
    report = SanitizeReport()
    root = paper_dir.resolve()
    excluded = [(root / d).resolve() for d in exclude_dirs]
    fig_root = figures_dir.resolve() if figures_dir is not None and figures_dir.is_dir() else None
    template_envs = frozenset(environments)
    defined: set[str] = set()
    seen: set[Path] = set()

    def visit(rel: str, depth: int, origin: tuple[str, int, int] | None) -> None:
        path = (root / rel).resolve()
        if path in seen:
            return
        seen.add(path)
        try:  # never through a link (a link planted after the caller's check is refused here)
            text = _decode_source(paper_files.read_bytes(root, root / rel))
        except PaperFileLink:
            report.findings.append(_at(origin, rel, "file_link", detail=rel))
            return
        except ValueError:
            report.findings.append(_at(origin, rel, "file_too_large"))
            return
        except OSError:
            report.findings.append(_at(origin, rel, "input_missing", detail=rel))
            return
        if text is None:
            report.findings.append(_at(origin, rel, "not_utf8"))
            return
        report.files.append(rel)
        report.texts[rel] = text
        report.findings.extend(
            sanitize_text(text, file=rel, mode="strict", environments=template_envs, defined=defined)
        )
        code = code_view(text)
        index = LineIndex.of(text)
        for offset, name in control_words(text):
            if name not in _PATH_COMMANDS:
                continue
            live = code[offset] == "\\"  # not in a comment, verbatim text or a URL
            line, col = index.position(offset)
            here = (rel, line, col)
            i = skip_space(text, offset + 1 + len(name))
            if name == "includegraphics":
                if i < len(text) and text[i] == "*":
                    i = skip_space(text, i + 1)
                if i < len(text) and text[i] == "[":
                    opt = read_group(text, i, "[")
                    i = skip_space(text, opt[1]) if opt else i
            group = read_group(text, i)
            if group is None:
                report.findings.append(_at(here, rel, "input_without_braces", token="\\" + name))
                continue
            target = group[0].strip()
            reason = check_relative_path(target)
            if reason is not None:
                report.findings.append(_at(here, rel, "unsafe_path", token="\\" + name, detail=reason))
                continue
            if not live:
                continue
            if name == "includegraphics":
                _figure(target, here)
                continue
            candidate = target if target.endswith(".tex") else f"{target}.tex"
            if "." in Path(target).name and not target.endswith(".tex"):
                report.findings.append(_at(here, rel, "unsafe_path", token="\\" + name, detail="extension"))
                continue
            if (root / candidate).is_symlink():  # a link, wherever it points (papers.file_link)
                report.findings.append(_at(here, rel, "file_link", token="\\" + name, detail=candidate))
                continue
            real = (root / candidate).resolve()
            if not _inside(real, root) or any(_inside(real, ex) for ex in excluded):
                report.findings.append(_at(here, rel, "path_outside_paper", token="\\" + name, detail=target))
                continue
            if not real.is_file():
                report.findings.append(_at(here, rel, "input_missing", token="\\" + name, detail=candidate))
                continue
            if depth >= MAX_INPUT_DEPTH:
                report.findings.append(_at(here, rel, "input_depth", token="\\" + name, detail=candidate))
                continue
            visit(real.relative_to(root).as_posix(), depth + 1, here)

    def _figure(target: str, here: tuple[str, int, int]) -> None:
        rel = here[0]
        if not target.lower().endswith(FIGURE_EXTENSIONS):
            report.findings.append(
                _at(here, rel, "unsafe_path", token="\\includegraphics", detail="extension")
            )
            return
        real = (root / target).resolve()
        if real.is_file():
            if not _inside(real, root) or any(_inside(real, ex) for ex in excluded):
                report.findings.append(
                    _at(here, rel, "path_outside_paper", token="\\includegraphics", detail=target)
                )
                return
            report.graphics[target] = real
            return
        if fig_root is not None and target.startswith("figures/"):
            alt = (fig_root / target.removeprefix("figures/")).resolve()
            if alt.is_file():
                if not _inside(alt, fig_root):
                    report.findings.append(
                        _at(here, rel, "path_outside_paper", token="\\includegraphics", detail=target)
                    )
                    return
                report.graphics[target] = alt
                return
        report.findings.append(_at(here, rel, "figure_missing", token="\\includegraphics", detail=target))

    for rel in files:
        reason = check_relative_path(rel)
        if reason is not None:
            report.findings.append(
                SourceFinding(file=rel, line=1, column=1, code="unsafe_path", detail=reason)
            )
            continue
        if (root / rel).is_symlink():  # a section file that is a link, wherever it points (papers.file_link)
            report.findings.append(SourceFinding(file=rel, line=1, column=1, code="file_link", detail=rel))
            continue
        real = (root / rel).resolve()
        if not _inside(real, root):
            report.findings.append(
                SourceFinding(file=rel, line=1, column=1, code="path_outside_paper", detail=rel)
            )
            continue
        visit(rel, 0, None)
    return report


def _at(
    where: tuple[str, int, int] | None,
    rel: str,
    code: FindingCode,
    *,
    token: str | None = None,
    detail: str | None = None,
) -> SourceFinding:
    file, line, col = where if where is not None else (rel, 1, 1)
    return SourceFinding(file=file, line=line, column=col, code=code, token=token, detail=detail)


def sanitize_template_files(root: Path, files: Iterable[str]) -> list[SourceFinding]:
    """Template mode over the template's TeX files (``main.tex``, ``.sty``, ``.cls``)."""
    found: list[SourceFinding] = []
    base = root.resolve()
    for rel in files:
        path = (base / rel).resolve()
        if not _inside(path, base) or not path.is_file():
            found.append(SourceFinding(file=rel, line=1, column=1, code="path_outside_paper", detail=rel))
            continue
        try:
            text = _read_source(path)
        except (ValueError, OSError):
            found.append(SourceFinding(file=rel, line=1, column=1, code="file_too_large"))
            continue
        if text is None:
            found.append(SourceFinding(file=rel, line=1, column=1, code="not_utf8"))
            continue
        found.extend(sanitize_text(text, file=rel, mode="template"))
        stripped = strip_comments(text)
        index = LineIndex.of(text)
        for offset, name in control_words(stripped, at_letter=True):
            if name not in _TEMPLATE_PATH_COMMANDS:
                continue
            i = skip_space(stripped, offset + 1 + len(name))
            if i < len(stripped) and stripped[i] == "[":
                opt = read_group(stripped, i, "[")
                i = skip_space(stripped, opt[1]) if opt else i
            group = read_group(stripped, i)
            if group is None:
                continue
            targets = re.findall(r"\{([^{}]*)\}", group[0]) if name == "graphicspath" else [group[0]]
            for target in targets:
                target = target.strip().rstrip("/")
                if not target or "@@ORANGE" in target or "#" in target or "\\" in target:
                    continue
                reason = check_relative_path(target)
                if reason is not None:
                    line, col = index.position(offset)
                    found.append(
                        SourceFinding(
                            file=rel,
                            line=line,
                            column=col,
                            code="unsafe_path",
                            token="\\" + name,
                            detail=reason,
                        )
                    )
    return found
