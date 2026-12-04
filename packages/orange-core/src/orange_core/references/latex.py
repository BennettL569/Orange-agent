"""LaTeX source → Markdown for agents to read (``docs/dev/REFERENCES.md`` §4.4).

Deterministic, standard library only, and deliberately simple: the goal is the *text a reader of the
paper sees* — sections, paragraphs, lists, captions, citations and math — not a faithful rendering.

**Hidden text is removed** (the LaTeX counterpart of the knowledge base's visible-text rule for PDFs,
``docs/dev/KNOWLEDGE.md`` §4: authors have hidden instructions to AI reviewers in their sources). What a
reader of the compiled paper cannot see never reaches the Markdown, and each kind is counted in
:attr:`LatexDocument.hidden_removed`:

* ``comment`` — ``%`` comments (not ``\\%``) with text; ``comment_env`` — ``comment`` environments;
* ``iffalse`` — ``\\iffalse … \\fi`` blocks (their ``\\else`` branch is kept);
* ``phantom`` — ``\\phantom``, ``\\hphantom``, ``\\vphantom``;
* ``white_text`` — ``\\textcolor{white}{…}``, ``\\color{white}`` up to the end of its group, and the same
  for colours defined as white (``\\definecolor{x}{rgb}{1,1,1}``, ``\\colorlet{x}{white}`` …);
* ``zero_size`` — ``\\scalebox{0}{…}``, ``\\resizebox{0pt}{…}{…}``; ``tiny_font`` — ``\\fontsize`` below
  1 pt up to the end of its group.

Includes (``\\input``, ``\\include``, ``\\subfile``, ``\\import``, ``\\subimport``) are expanded from the
source folder only (no absolute paths, nothing outside it, no links), at most :data:`MAX_DEPTH` deep,
cycles ignored, at most :data:`MAX_TOTAL_CHARS` characters in all.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from orange_core.references.errors import FulltextUnreadable

__all__ = [
    "MAX_DEPTH",
    "MAX_TOTAL_CHARS",
    "LatexDocument",
    "convert_latex",
    "find_main_file",
    "latex_to_markdown",
    "strip_comments",
]

MAX_DEPTH = 8
MAX_TOTAL_CHARS = 5_000_000
MAIN_NAMES = ("main.tex", "ms.tex", "paper.tex", "article.tex", "manuscript.tex")
_TEX_SUFFIXES = (".tex", ".ltx")


@dataclass
class LatexDocument:
    markdown: str
    title: str = ""
    main_file: str = ""
    files: list[str] = field(default_factory=list)
    """Source files read (main first), relative to the source folder."""
    hidden_removed: dict[str, int] = field(default_factory=dict)
    refused_includes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------------------------
# low-level scanning
# --------------------------------------------------------------------------------------------

_CMD_RE = re.compile(r"\\([A-Za-z@]+\*?|.)", re.DOTALL)
_BEGIN_RE = re.compile(r"\\begin\s*\{([^}]*)\}")


def _count(counts: dict[str, int], kind: str, n: int = 1) -> None:
    if n:
        counts[kind] = counts.get(kind, 0) + n


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _group_end(text: str, i: int, open_c: str = "{", close_c: str = "}") -> int:
    """Index after the group starting at ``text[i] == open_c`` (escaped delimiters ignored); ``len``
    when it is not closed."""
    depth = 0
    n = len(text)
    j = i
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return n


def _read_group(text: str, i: int) -> tuple[str | None, int]:
    """``(content, end)`` of a ``{…}`` group at ``i`` (after whitespace); ``(None, i)`` if there is none."""
    j = _skip_ws(text, i)
    if j < len(text) and text[j] == "{":
        end = _group_end(text, j)
        return text[j + 1 : end - 1] if end <= len(text) and text[end - 1 : end] == "}" else text[
            j + 1 :
        ], end
    return None, i


def _read_optional(text: str, i: int) -> tuple[str | None, int]:
    """``(content, end)`` of a ``[…]`` argument at ``i`` (after whitespace)."""
    j = _skip_ws(text, i)
    if j < len(text) and text[j] == "[":
        depth = 0
        k = j
        while k < len(text):
            c = text[k]
            if c == "\\":
                k += 2
                continue
            if c == "{":
                k = _group_end(text, k)
                continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    return text[j + 1 : k], k + 1
            k += 1
        return text[j + 1 :], len(text)
    return None, i


def _skip_optionals(text: str, i: int) -> int:
    while True:
        opt, j = _read_optional(text, i)
        if opt is None:
            return i
        i = j


def _enclosing_group_end(text: str, i: int) -> int:
    """Index of the ``}`` closing the group ``text[i]`` is in (``len`` at top level)."""
    depth = 0
    n = len(text)
    j = i
    while j < n:
        c = text[j]
        if c == "\\":
            # an \end{...} also ends the scope of a declaration made in the environment
            if depth == 0 and text.startswith("\\end{", j):
                return j
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return j
            depth -= 1
        j += 1
    return n


# --------------------------------------------------------------------------------------------
# comments and conditionals
# --------------------------------------------------------------------------------------------


def strip_comments(text: str, counts: dict[str, int] | None = None) -> str:
    """Remove ``%`` comments (an even number of backslashes before ``%`` makes it a comment). A comment
    that ends a line also removes the line break (TeX semantics); comments with text are counted."""
    counts = counts if counts is not None else {}
    lines = text.split("\n")
    out: list[str] = []
    for idx, line in enumerate(lines):
        last = idx == len(lines) - 1
        pos = _comment_start(line)
        if pos is None:
            out.append(line if last else line + "\n")
            continue
        if line[pos + 1 :].strip():
            _count(counts, "comment")
        kept = line[:pos]
        # "%" joins the line with the next one; a line that was only a comment vanishes with its break
        if kept.strip():
            out.append(kept)
    return "".join(out)


def _comment_start(line: str) -> int | None:
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c == "\\":
            i += 2
            continue
        if c == "%":
            return i
        i += 1
    return None


_COMMENT_ENV_RE = re.compile(r"\\begin\s*\{comment\}.*?(?:\\end\s*\{comment\}|\Z)", re.DOTALL)
_IF_TOKEN_RE = re.compile(r"\\(if[A-Za-z@]*|fi|else|newif)(?![A-Za-z@])")
#: ``\if…`` names that do not open a conditional (no ``\fi``)
_NOT_CONDITIONALS = frozenset({"iff", "ifthenelse"})


def _strip_comment_envs(text: str, counts: dict[str, int]) -> str:
    def repl(_m: re.Match[str]) -> str:
        _count(counts, "comment_env")
        return ""

    return _COMMENT_ENV_RE.sub(repl, text)


def _strip_iffalse(text: str, counts: dict[str, int]) -> str:
    """Remove ``\\iffalse … (\\else …) \\fi``, keeping the ``\\else`` branch; nested ``\\if…`` counted."""
    out: list[str] = []
    pos = 0
    tokens = list(_IF_TOKEN_RE.finditer(text))
    k = 0
    while k < len(tokens):
        tok = tokens[k]
        if tok.start() < pos or tok.group(1) != "iffalse":
            k += 1
            continue
        if k > 0 and tokens[k - 1].group(1) == "newif" and tokens[k - 1].end() == tok.start():
            k += 1
            continue
        depth = 1
        else_at: int | None = None
        end_at: int | None = None
        m = k + 1
        while m < len(tokens):
            t = tokens[m]
            name = t.group(1)
            if name == "newif":
                m += 2  # "\newif\iffoo" defines, does not open
                continue
            if name.startswith("if") and name not in _NOT_CONDITIONALS:
                depth += 1
            elif name == "fi":
                depth -= 1
                if depth == 0:
                    end_at = m
                    break
            elif name == "else" and depth == 1 and else_at is None:
                else_at = m
            m += 1
        _count(counts, "iffalse")
        out.append(text[pos : tok.start()])
        if end_at is None:  # never closed: everything after it is skipped by TeX too
            pos = len(text)
            break
        if else_at is not None:
            out.append(text[tokens[else_at].end() : tokens[end_at].start()])
        pos = tokens[end_at].end()
        k = end_at + 1
    out.append(text[pos:])
    return "".join(out)


# --------------------------------------------------------------------------------------------
# includes
# --------------------------------------------------------------------------------------------

_INCLUDE_RE = re.compile(
    r"\\(?P<cmd>input|include|subfile|import|subimport|subincludefrom|includefrom)(?![A-Za-z@])"
)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _unsafe_path_text(value: str) -> bool:
    return "\x00" in value or value.startswith(("/", "~", "|")) or "\\" in value or ":" in value


def _resolve_include(root: Path, base: str, name: str) -> Path | None:
    """The file an include names, inside ``root`` (``None``: missing or not allowed)."""
    name = name.strip().strip('"')
    if not name or _unsafe_path_text(name) or _unsafe_path_text(base):
        return None
    rel_parts = [p for p in (base + "/" + name).split("/") if p not in ("", ".")]
    if ".." in rel_parts:
        return None
    candidates = [rel_parts]
    if not rel_parts[-1].lower().endswith(_TEX_SUFFIXES):
        candidates.insert(0, [*rel_parts[:-1], rel_parts[-1] + ".tex"])
    for parts in candidates:
        path = root.joinpath(*parts)
        cur = root
        bad = False
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                bad = True
                break
        if not bad and path.is_file():
            return path
    return None


class _Expander:
    def __init__(self, root: Path, main: Path, counts: dict[str, int]) -> None:
        self.root = root
        main_dir = main.parent.relative_to(root).as_posix()
        self.main_base = "" if main_dir == "." else main_dir
        self.counts = counts
        self.files: list[str] = []
        self.refused: list[str] = []
        self.total = 0

    def load(self, path: Path) -> str:
        text = _decode(path.read_bytes())
        text = strip_comments(text, self.counts)
        text = _strip_comment_envs(text, self.counts)
        return _strip_iffalse(text, self.counts)

    def expand(self, path: Path, depth: int, stack: tuple[Path, ...]) -> str:
        rel = path.relative_to(self.root).as_posix()
        if rel not in self.files:
            self.files.append(rel)
        text = self.load(path)
        self.total += len(text)
        base = path.parent.relative_to(self.root).as_posix()
        base = "" if base == "." else base
        out: list[str] = []
        pos = 0
        for m in _INCLUDE_RE.finditer(text):
            if m.start() < pos:
                continue
            cmd = m.group("cmd")
            i = m.end()
            if cmd in ("import", "subimport", "includefrom", "subincludefrom"):
                folder, i = _read_group(text, i)
                name, i = _read_group(text, i)
                if folder is None or name is None:
                    continue
                folder = folder.strip()
                if _unsafe_path_text(folder):
                    out.append(text[pos : m.start()])
                    pos = i
                    self.refused.append(f"{folder}{name.strip()}")
                    continue
                inc_base = f"{base}/{folder}" if cmd.startswith("sub") else f"{self.main_base}/{folder}"
            else:
                name, j = _read_group(text, i)
                if name is None:
                    if cmd != "input":
                        continue
                    bare = re.match(r"[ \t]+([^\s\\{}%]+)", text[i:])
                    if bare is None:
                        continue
                    name, j = bare.group(1), i + bare.end()
                i = j
                inc_base = base if cmd == "subfile" else self.main_base
            out.append(text[pos : m.start()])
            pos = i
            target = _resolve_include(self.root, inc_base, name)
            if target is None:
                self.refused.append(name.strip())
                continue
            if depth >= MAX_DEPTH or target in stack or self.total > MAX_TOTAL_CHARS:
                continue
            body = self.expand(target, depth + 1, (*stack, target))
            if cmd in ("subfile",):
                body = _document_body(body)
            out.append("\n" + body + "\n")
        out.append(text[pos:])
        return "".join(out)


# --------------------------------------------------------------------------------------------
# hidden constructs
# --------------------------------------------------------------------------------------------

_WHITE_SPECS = {
    "rgb": lambda v: _floats(v) == [1.0, 1.0, 1.0],
    "RGB": lambda v: _floats(v) == [255.0, 255.0, 255.0],
    "gray": lambda v: _floats(v) == [1.0],
    "HTML": lambda v: v.strip().upper() in ("FFFFFF", "#FFFFFF"),
    "cmyk": lambda v: _floats(v) == [0.0, 0.0, 0.0, 0.0],
}


def _floats(value: str) -> list[float]:
    try:
        return [float(x) for x in re.split(r"[,\s]+", value.strip()) if x]
    except ValueError:
        return []


def _white_names(text: str) -> set[str]:
    names = {"white"}
    for m in re.finditer(r"\\definecolor\s*\{([^}]*)\}\s*\{([^}]*)\}\s*\{([^}]*)\}", text):
        check = _WHITE_SPECS.get(m.group(2).strip())
        if check is not None and check(m.group(3)):
            names.add(m.group(1).strip())
    changed = True
    while changed:
        changed = False
        for m in re.finditer(r"\\colorlet\s*\{([^}]*)\}\s*\{([^}]*)\}", text):
            target, source = m.group(1).strip(), m.group(2).strip()
            if source in names and target not in names:
                names.add(target)
                changed = True
    return names


def _is_white(text: str, i: int, names: set[str]) -> tuple[bool, int]:
    """Whether the colour spec at ``i`` (``[model]{value}`` or ``{name}``) is white; and its end."""
    model, j = _read_optional(text, i)
    value, k = _read_group(text, j)
    if value is None:
        return False, i
    if model is not None:
        check = _WHITE_SPECS.get(model.strip())
        return bool(check is not None and check(value)), k
    name = value.strip()
    return name in names or name.startswith("white!100"), k


def _strip_hidden(text: str, counts: dict[str, int]) -> str:
    names = _white_names(text)
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        m = _CMD_RE.match(text, i)
        if m is None:  # pragma: no cover - "\\" at the very end
            out.append(c)
            i += 1
            continue
        name = m.group(1)
        j = m.end()
        if name in ("phantom", "hphantom", "vphantom"):
            _, end = _read_group(text, j)
            if end > j:
                _count(counts, "phantom")
                i = end
                continue
        elif name == "textcolor":
            white, k = _is_white(text, j, names)
            if white:
                _, end = _read_group(text, k)
                _count(counts, "white_text")
                i = end
                continue
        elif name == "color":
            white, k = _is_white(text, j, names)
            if white:
                _count(counts, "white_text")
                i = _enclosing_group_end(text, k)
                continue
        elif name == "scalebox":
            factor, k = _read_group(text, j)
            if factor is not None and _floats(factor) == [0.0]:
                k = _skip_optionals(text, k)
                _, end = _read_group(text, k)
                _count(counts, "zero_size")
                i = end
                continue
        elif name in ("resizebox", "resizebox*"):
            width, k = _read_group(text, j)
            height, k2 = _read_group(text, k)
            if (
                width is not None
                and height is not None
                and (_is_zero_length(width) or _is_zero_length(height))
            ):
                _, end = _read_group(text, k2)
                _count(counts, "zero_size")
                i = end
                continue
        elif name == "fontsize":
            size, k = _read_group(text, j)
            if size is not None and _tiny(size):
                _count(counts, "tiny_font")
                i = _enclosing_group_end(text, k)
                continue
        out.append(text[i:j])
        i = j
    return "".join(out)


def _is_zero_length(value: str) -> bool:
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(pt|mm|cm|in|em|ex|bp|sp)?\s*", value)
    return bool(m) and float(m.group(1)) == 0.0


def _tiny(value: str) -> bool:
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(pt)?\s*", value)
    return bool(m) and float(m.group(1)) < 1.0


# --------------------------------------------------------------------------------------------
# conversion
# --------------------------------------------------------------------------------------------

_MATH_ENVS = frozenset(
    f"{e}{s}"
    for e in (
        "equation",
        "align",
        "gather",
        "multline",
        "eqnarray",
        "flalign",
        "alignat",
        "displaymath",
        "math",
        "dmath",
    )
    for s in ("", "*")
)
_VERBATIM_ENVS = frozenset({"verbatim", "verbatim*", "lstlisting", "minted", "Verbatim"})
_FLOAT_ENVS = frozenset(
    f"{e}{s}"
    for e in ("figure", "table", "wrapfigure", "wraptable", "algorithm", "subfigure")
    for s in ("", "*")
)
_DROP_ENVS = frozenset({"tikzpicture", "pgfpicture", "picture", "titlepage"})
_LIST_ENVS = frozenset({"itemize", "enumerate", "description", "compactitem", "compactenum"})
_SECTIONS = {
    "part": "##",
    "chapter": "##",
    "section": "##",
    "subsection": "###",
    "subsubsection": "####",
    "paragraph": "####",
    "subparagraph": "####",
}
_CITE_RE = re.compile(r"(?:[Cc]ite[a-z]*|[a-z]*cite[a-z]*|citealp|citealt|citenum)\*?")
_REF_CMDS = frozenset(
    {"ref", "eqref", "autoref", "cref", "Cref", "pageref", "vref", "nameref", "Autoref", "subref", "cpageref"}
)
#: command → number of mandatory arguments dropped with it
_DROP_ARGS = {
    "label": 1,
    "includegraphics": 1,
    "bibliographystyle": 1,
    "vspace": 1,
    "vspace*": 1,
    "hspace": 1,
    "hspace*": 1,
    "thispagestyle": 1,
    "pagestyle": 1,
    "setlength": 2,
    "addtolength": 2,
    "setcounter": 2,
    "addtocounter": 2,
    "newcommand": 2,
    "renewcommand": 2,
    "providecommand": 2,
    "newcommand*": 2,
    "renewcommand*": 2,
    "DeclareMathOperator": 2,
    "newenvironment": 3,
    "renewenvironment": 3,
    "definecolor": 3,
    "colorlet": 2,
    "color": 1,
    "pagecolor": 1,
    "usepackage": 1,
    "RequirePackage": 1,
    "graphicspath": 1,
    "nocite": 1,
    "bibliography": 1,
    "addbibresource": 1,
    "hypersetup": 1,
    "linenumbers": 0,
    "fontsize": 2,
    "acmConference": 1,
    "acmBooktitle": 1,
    "acmDOI": 1,
    "acmISBN": 1,
    "acmYear": 1,
    "copyrightyear": 1,
    "setcopyright": 1,
    "keywords": 0,
    "ccsdesc": 1,
    "affiliation": 1,
    "institute": 1,
    "email": 1,
    "orcid": 1,
    "address": 1,
    "thanks": 1,
    "author": 1,
    "date": 1,
    "title": 1,
    "markboth": 2,
    "markright": 1,
    "newtheorem": 2,
    "crefname": 3,
    "Crefname": 3,
}
_ESCAPES = {
    "%": "%",
    "&": "&",
    "_": "_",
    "#": "#",
    "$": "$",
    "{": "{",
    "}": "}",
    " ": " ",
    ",": " ",
    ";": " ",
    ":": " ",
    "!": "",
    "/": "",
    "-": "",
    "@": "",
    "\\": "\n",
    "ldots": "…",
    "dots": "…",
    "textellipsis": "…",
    "LaTeX": "LaTeX",
    "TeX": "TeX",
    "S": "§",
    "P": "¶",
    "textbackslash": "\\",
    "textasciitilde": "~",
    "textasciicircum": "^",
    "textbar": "|",
    "textless": "<",
    "textgreater": ">",
    "textendash": "–",
    "textemdash": "—",
    "textquoteleft": "‘",
    "textquoteright": "’",
    "textquotedblleft": "“",
    "textquotedblright": "”",
    "copyright": "©",
    "item": "\n- ",
    "par": "\n\n",
    "newline": "\n",
    "linebreak": "\n",
    "and": ", ",
    "AND": ", ",
    "quad": " ",
    "qquad": " ",
    "enspace": " ",
    "ss": "ß",
    "ae": "æ",
    "oe": "œ",
    "o": "ø",
    "aa": "å",
    "l": "ł",
    "i": "ı",
}
_ACCENTS = frozenset("'`^\"~=.uvHckrbdt")


class _Converter:
    def __init__(self) -> None:
        self.protected: list[str] = []

    # --- protection of math and verbatim -------------------------------------------------------
    def _protect(self, value: str) -> str:
        self.protected.append(value)
        return f"\x00{len(self.protected) - 1}\x00"

    def restore(self, text: str) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda m: self.protected[int(m.group(1))], text)

    def protect_math(self, text: str) -> str:
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            c = text[i]
            if c == "\\":
                m = _BEGIN_RE.match(text, i)
                if m and (m.group(1) in _MATH_ENVS or m.group(1) in _VERBATIM_ENVS):
                    env = m.group(1)
                    end_tag = f"\\end{{{env}}}"
                    end = text.find(end_tag, m.end())
                    stop = n if end < 0 else end + len(end_tag)
                    inner = text[m.end() : (n if end < 0 else end)]
                    if env in _VERBATIM_ENVS:
                        inner = (
                            re.sub(r"^\s*(\[[^\]]*\])?(\{[^}]*\})?", "", inner) if env == "minted" else inner
                        )
                        out.append(self._protect("\n```\n" + inner.strip("\n") + "\n```\n"))
                    else:
                        out.append(self._protect("\n$$\n" + _math_text(inner) + "\n$$\n"))
                    i = stop
                    continue
                if text.startswith("\\[", i):
                    end = text.find("\\]", i + 2)
                    stop = n if end < 0 else end + 2
                    out.append(
                        self._protect("\n$$\n" + _math_text(text[i + 2 : (n if end < 0 else end)]) + "\n$$\n")
                    )
                    i = stop
                    continue
                if text.startswith("\\(", i):
                    end = text.find("\\)", i + 2)
                    stop = n if end < 0 else end + 2
                    out.append(self._protect("$" + text[i + 2 : (n if end < 0 else end)].strip() + "$"))
                    i = stop
                    continue
                out.append(text[i : i + 2])
                i += 2
                continue
            if c == "$":
                display = text.startswith("$$", i)
                delim = "$$" if display else "$"
                end = _find_unescaped(text, delim, i + len(delim))
                stop = n if end < 0 else end + len(delim)
                inner = text[i + len(delim) : (n if end < 0 else end)].strip()
                out.append(self._protect(f"\n$$\n{inner}\n$$\n" if display else f"${inner}$"))
                i = stop
                continue
            out.append(c)
            i += 1
        return "".join(out)

    # --- main pass ---------------------------------------------------------------------------
    def convert(self, text: str) -> str:
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            c = text[i]
            if c == "\\":
                i = self._command(text, i, out)
                continue
            if c in "{}":
                i += 1
                continue
            if c == "~":
                out.append(" ")
            elif c == "&":
                out.append(" | ")
            elif c == "`" and text.startswith("``", i):
                out.append("“")
                i += 2
                continue
            elif c == "'" and text.startswith("''", i):
                out.append("”")
                i += 2
                continue
            else:
                out.append(c)
            i += 1
        return "".join(out)

    def _group_text(self, text: str, i: int) -> tuple[str, int]:
        content, end = _read_group(text, i)
        return (self.convert(content) if content is not None else ""), end

    def _command(self, text: str, i: int, out: list[str]) -> int:
        m = _CMD_RE.match(text, i)
        if m is None:  # pragma: no cover
            return i + 1
        name = m.group(1)
        j = m.end()
        if name in _ACCENTS and len(name) == 1:
            arg, end = _read_group(text, j)
            if arg is not None:
                out.append(self.convert(arg))
                return end
            return j
        if name in _ESCAPES:
            out.append(_ESCAPES[name])
            if name == "\\":
                return _skip_optionals(text, j)
            if name == "item":
                label, k = _read_optional(text, j)
                if label is not None:
                    out.append(self.convert(label).strip() + " ")
                    return k
            return j
        if name == "begin":
            return self._begin(text, j, out)
        if name == "end":
            env, k = _read_group(text, j)
            env = (env or "").strip()
            if env in ("abstract", "thebibliography") or env in _LIST_ENVS:
                out.append("\n\n")
            return k
        base = name.rstrip("*")
        if base in _SECTIONS:
            k = _skip_optionals(text, j)
            title, k = self._group_text(text, k)
            out.append(f"\n\n{_SECTIONS[base]} {_one_line(title)}\n\n")
            return k
        if name in _REF_CMDS or base in _REF_CMDS:
            _, k = _read_group(text, _skip_optionals(text, j))
            out.append("[ref]")
            return k
        if base == "nocite":
            _, k = _read_group(text, j)
            return k
        if _CITE_RE.fullmatch(name):
            k = _skip_optionals(text, j)
            keys, k = _read_group(text, k)
            if keys is not None:
                listed = ", ".join(x.strip() for x in keys.split(",") if x.strip())
                out.append(f"[cite: {listed}]")
                return k
            return j
        if name == "bibitem":
            k = _skip_optionals(text, j)
            key, k = _read_group(text, k)
            out.append(f"\n\n- [{(key or '').strip()}] ")
            return k
        if name == "newblock":
            out.append(" ")
            return j
        if name == "footnote":
            k = _skip_optionals(text, j)
            note, k = self._group_text(text, k)
            out.append(f" (footnote: {_one_line(note)})")
            return k
        if name == "url":
            arg, k = _read_group(text, j)
            out.append(arg or "")
            return k
        if name == "href":
            url, k = _read_group(text, j)
            label, k = self._group_text(text, k)
            out.append(f"{label} ({url})" if url else label)
            return k
        if name == "caption":
            k = _skip_optionals(text, j)
            caption, k = self._group_text(text, k)
            out.append(f"\n\nCaption: {_one_line(caption)}\n\n")
            return k
        if name in _DROP_ARGS:
            k = j
            for _ in range(_DROP_ARGS[name]):
                k = _skip_optionals(text, k)
                _, k = _read_group(text, k)
            return _skip_optionals(text, k)
        # generic: keep the text of the first mandatory argument
        k = _skip_optionals(text, j)
        arg, end = _read_group(text, k)
        if arg is not None:
            out.append(self.convert(arg))
            return end
        return j

    def _begin(self, text: str, j: int, out: list[str]) -> int:
        env, k = _read_group(text, j)
        env = (env or "").strip()
        if env in _FLOAT_ENVS or env in _DROP_ENVS:
            end = _env_end(text, env, k)
            if env in _FLOAT_ENVS:
                for cap in _captions(text[k:end]):
                    out.append(f"\n\nCaption: {_one_line(self.convert(cap))}\n\n")
            return _env_close(text, env, end)
        if env == "abstract":
            out.append("\n\n## Abstract\n\n")
            return _skip_optionals(text, k)
        if env == "thebibliography":
            _, k = _read_group(text, k)  # widest label
            out.append("\n\n## References\n\n")
            return k
        if env in _LIST_ENVS:
            out.append("\n")
            return _skip_optionals(text, k)
        if env in ("tabular", "tabular*", "tabularx", "array", "longtable"):
            if env in ("tabular*", "tabularx"):
                _, k = _read_group(text, k)
            k = _skip_optionals(text, k)
            _, k = _read_group(text, k)  # column spec
            return k
        return _skip_optionals(text, k)


_MATH_DROP_RE = re.compile(r"\\(?:label\s*\{[^{}]*\}|nonumber(?![A-Za-z@])|notag(?![A-Za-z@]))")


def _math_text(inner: str) -> str:
    """Display math as written, without equation labels and numbering switches (not seen by a reader)."""
    return _MATH_DROP_RE.sub("", inner).strip()


def _find_unescaped(text: str, needle: str, start: int) -> int:
    i = start
    while True:
        idx = text.find(needle, i)
        if idx < 0:
            return -1
        backslashes = 0
        k = idx - 1
        while k >= 0 and text[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 0:
            return idx
        i = idx + 1


def _env_end(text: str, env: str, start: int) -> int:
    """Start index of the ``\\end{env}`` closing an environment that began before ``start``."""
    begin_re = re.compile(r"\\(begin|end)\s*\{" + re.escape(env) + r"\}")
    depth = 1
    for m in begin_re.finditer(text, start):
        depth += 1 if m.group(1) == "begin" else -1
        if depth == 0:
            return m.start()
    return len(text)


def _env_close(text: str, env: str, end: int) -> int:
    m = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}").match(text, end)
    return m.end() if m else end


def _captions(text: str) -> list[str]:
    found: list[str] = []
    for m in re.finditer(r"\\(?:sub)?caption(?:of)?\*?(?![A-Za-z@])", text):
        k = _skip_optionals(text, m.end())
        if "captionof" in m.group(0):
            _, k = _read_group(text, k)
        content, _ = _read_group(text, k)
        if content:
            found.append(content)
    return found


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _normalise(text: str) -> str:
    text = re.sub(r"\n- [ \t]*\n\s*", "\n- ", text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out = "\n".join(ln for ln in lines if ln != "-")
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip() + "\n"


def _document_body(text: str) -> str:
    start = re.search(r"\\begin\s*\{document\}", text)
    if start is None:
        return text
    end = re.search(r"\\end\s*\{document\}", text[start.end() :])
    return text[start.end() : start.end() + end.start()] if end else text[start.end() :]


def _title(text: str, converter: Callable[[str], str]) -> str:
    m = re.search(r"\\title(?![A-Za-z@])", text)
    if m is None:
        return ""
    k = _skip_optionals(text, m.end())
    content, _ = _read_group(text, k)
    return _one_line(converter(content or ""))


_BIB_CMD_RE = re.compile(r"\\(?:bibliography\s*\{[^}]*\}|printbibliography(?:\s*\[[^\]]*\])?)")


def _with_bbl(expanded: str, main: Path, expander: _Expander) -> str:
    """``expanded`` with the reference list of ``<main>.bbl`` (``thebibliography`` format, as BibTeX
    writes it) where ``\\bibliography{…}`` stands, unless the source has its own list."""
    bbl = main.with_suffix(".bbl")
    if "thebibliography" in expanded or not bbl.is_file() or bbl.is_symlink():
        return expanded
    text = expander.load(bbl)
    begin = re.search(r"\\begin\s*\{thebibliography\}", text)
    if begin is None:
        return expanded
    expander.files.append(bbl.relative_to(expander.root).as_posix())
    listing = text[begin.start() :]
    m = _BIB_CMD_RE.search(expanded)
    if m is not None:
        return expanded[: m.start()] + listing + expanded[m.end() :]
    end = re.search(r"\\end\s*\{document\}", expanded)
    return expanded[: end.start()] + listing + expanded[end.start() :] if end else expanded + listing


def convert_latex(text: str, counts: dict[str, int] | None = None) -> tuple[str, str]:
    """``(title, markdown body)`` of an expanded LaTeX document (comments already stripped)."""
    counts = counts if counts is not None else {}
    text = _strip_hidden(text, counts)
    conv = _Converter()
    protected = conv.protect_math(text)
    title = conv.restore(_title(protected, conv.convert))
    body = conv.restore(conv.convert(_document_body(protected)))
    return title, body


def find_main_file(root: Path) -> Path | None:
    """The main ``.tex`` file of a source folder: one with ``\\documentclass`` (``main.tex`` and friends
    first, then the largest); ``None`` if there is none."""
    candidates: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in _TEX_SUFFIXES:
            continue
        head = strip_comments(_decode(path.read_bytes()[:200_000]))
        if re.search(r"\\documentclass(?![A-Za-z@])", head) and re.search(r"\\begin\s*\{document\}", head):
            candidates.append(path)
    if not candidates:
        return None
    for name in MAIN_NAMES:
        for path in candidates:
            if path.name.lower() == name and path.parent == root:
                return path
    return max(candidates, key=lambda p: (p.stat().st_size, -len(p.parts)))


def latex_to_markdown(root: Path) -> LatexDocument:
    """Markdown of the paper whose LaTeX source is in ``root``. Raises :class:`FulltextUnreadable`
    (``reason=no_main_file``) when no file has ``\\documentclass`` and a document body."""
    main = find_main_file(root)
    if main is None:
        raise FulltextUnreadable("no main LaTeX file in the source", details={"reason": "no_main_file"})
    counts: dict[str, int] = {}
    expander = _Expander(root, main, counts)
    try:
        expanded = _with_bbl(expander.expand(main, 0, (main,)), main, expander)
        title, body = convert_latex(expanded, counts)
    except RecursionError as exc:
        raise FulltextUnreadable(
            "the LaTeX source is nested too deeply", details={"reason": "too_deep"}
        ) from exc
    heading = f"# {title}\n\n" if title else ""
    return LatexDocument(
        markdown=_normalise(heading + body),
        title=title,
        main_file=main.relative_to(root).as_posix(),
        files=expander.files,
        hidden_removed=counts,
        refused_includes=expander.refused,
    )
