"""Hard-coded user-facing strings (plan §5.13 "硬编码的字符串"): every literal string a CLI / server /
core report renders for the user must come from ``content/locales/{en,zh-CN}`` via ``msg()`` / ``t()``.
This offline check (standard library only, ``ast``) scans the output sinks of those packages;
docs/dev/CI.md §1.

    uv run python scripts/check_ui_strings.py                  # exit 1 on a violation
    uv run python scripts/check_ui_strings.py --root DIR --json report.json

Scope (never tests, test helpers — ``test_*.py``, ``testing*.py``, ``conftest.py`` — or ``__pycache__``):

* ``packages/orange-cli/src/orange_cli/**/*.py`` except ``orange_cli/testing.py``;
* ``packages/orange-server/src/orange_server/**/*.py``;
* ``packages/orange-core/src/orange_core/**/*.py`` modules that import ``t`` or ``error_message``
  from ``orange_core.i18n`` (they render user text: reports, questions, venue texts …) — only the
  report-builder sinks below apply to them.

Sinks — a call argument that is a string literal, an f-string, ``"…" % x``, ``"…".format()``,
``"a" + b`` or a conditional ``x if c else y`` of those:

* CLI / server: ``state.text(arg0)``, ``state.note(arg0)``, ``<…state|console|err>.print(*args)``,
  builtin ``print(*args)``, ``typer.echo/secho/confirm/prompt/BadParameter(arg0)``,
  ``click.echo(arg0)``, Rich ``Text(arg0)``, ``Text.assemble(...)`` (first element of tuples),
  ``<text>.append(arg0)`` when the receiver is a ``rich.text.Text`` built in the same function (or a
  name heuristic: ``text`` / ``line`` / ``label`` — a list named one of those is a false positive;
  rename it or move the text to the catalog), ``Table(title=, caption=)``,
  ``<table>.add_column(arg0)``, ``<table>.add_row(*args)`` (a ``rich.table.Table`` built in the same
  function, or named ``table``), ``Panel(arg0, title=, subtitle=)``, ``Rule(arg0)``,
  ``console.rule(arg0)``, ``Prompt.ask/Confirm.ask(arg0)``.
* Server only: a dict literal with a ``message`` / ``detail`` / ``hint`` / ``title`` / ``summary``
  key whose value is such a literal, when the same dict has NO ``code`` key (``code`` + an English
  fallback message is the accepted pattern: the UI renders ``errors.<code>`` / ``venues.import.<code>``).
* Core report modules: ``<lines|out|parts|md|buf>.append(arg0)``, ``.extend([...])`` elements,
  ``<fh>.write(arg0)``.

NOT sinks: logging calls; exception constructors (``CliError``, ``OrangeError`` subclasses,
``ValueError`` … — their English message is a fallback, the UI shows ``errors.<code>``);
FastAPI / Pydantic ``description=`` / ``summary=`` / ``help=`` (developer docs; CLI help comes from
``cli.help.*`` keys); docstrings; the arguments of ``msg()``, ``t()``, ``label(key, fallback)`` and
``error_message()``.

Allow-list, applied per text (a text is a violation when any token is not allowed):

1. Rich markup tags (``[bold]``, ``[/]``, ``[dim cyan]`` …) and ``{…}`` placeholders (f-strings,
   ``.format()``) are removed, as are ``%s``-style placeholders of ``"…" % x``;
2. the text is split on whitespace and surrounding punctuation is stripped; a token is allowed when
   it has no letter (numbers, punctuation, symbols, emoji), or is code-like (contains one of
   ``/ \\ = _ ~ @ $ # < > { } | ``, a digit, or a ``.`` / ``:`` between word characters: ``rank=8``,
   ``~/.ssh/id_ed25519``, ``v1.2``, ``cli.json``), or is one of the product / standard names in
   :data:`ALLOWED_WORDS` (the names users see in every language: the product itself, file formats,
   identifiers, standards and tools — not translatable prose).

Line pragma for the rare justified case: ``# i18n: allow — <reason>`` on the call's or the literal's
line (a pragma without a reason is itself a violation). On a function's ``def`` line it exempts the
sinks of the whole function — for prompt-input builders, whose English text goes to the model, not
to the user (plan §5.13: prompts are English by design). Prefer moving text to the catalog.

TeX source is not UI text: in core report modules a ``%``-prefixed line (a TeX comment) is allowed,
and ``\\section``-style commands are code-like tokens.

Exit status: 0 clean, 1 violations, 2 usage error. In GitHub Actions (``GITHUB_ACTIONS=true``) each
violation is also an ``::error`` annotation.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

CLI_PACKAGE = "packages/orange-cli/src/orange_cli"
SERVER_PACKAGE = "packages/orange-server/src/orange_server"
CORE_PACKAGE = "packages/orange-core/src/orange_core"

#: Product / standard names that read the same in every language (kept short; each is a name, not prose).
ALLOWED_WORDS = frozenset(
    {
        "Orange",
        "orange",  # the product
        "JSON",
        "CSV",
        "PDF",
        "URL",
        "DOI",
        "ORCID",
        "BibTeX",
        "LaTeX",
        "TeX",  # formats and identifiers
        "Python",
        "HTTP",
        "API",
        "ID",
        "R",  # tools, standards, the R language / rigor dimension label
    }
)

#: Receiver names of the core report-builder sinks (``lines.append(…)`` …).
REPORT_LIST_NAMES = frozenset({"lines", "out", "parts", "md", "buf"})
#: Name heuristics for Rich receivers not tracked as built in the same function.
TEXT_NAMES = frozenset({"text", "line", "label"})
TABLE_NAMES = frozenset({"table"})
#: Dict keys that carry user text when the dict has no ``code`` key (server only).
MESSAGE_KEYS = frozenset({"message", "detail", "hint", "title", "summary"})

_MARKUP_RE = re.compile(r"\[/?(?:[a-zA-Z][a-zA-Z0-9_]*(?:[ #][a-zA-Z0-9_#().=-]+)*)?\]")
_PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")
_PERCENT_RE = re.compile(r"%\([^)]*\)[sdif]|%[sdif%]")
_CODE_CHARS = frozenset("/\\=_~@$#<>{}|`")
_WORD_DOT_RE = re.compile(r"\w[.:]\w")
_PRAGMA_RE = re.compile(r"#\s*i18n:\s*allow\b(.*)$")

RICH_CLASSES = frozenset({"Text", "Table", "Panel", "Rule", "Prompt", "Confirm"})


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    sink: str
    text: str

    def __str__(self) -> str:
        return (
            f'{self.path}:{self.line}: {self.sink}: "{self.text}" — move it to '
            "content/locales/{en,zh-CN} and use msg()/t()"
        )


def _has_letter(token: str) -> bool:
    return any(ch.isalpha() for ch in token)


def _code_like(token: str) -> bool:
    if any(ch in _CODE_CHARS for ch in token):
        return True
    if any(ch.isdigit() for ch in token):
        return True
    return bool(_WORD_DOT_RE.search(token))


def _strip_punctuation(token: str) -> str:
    # code characters (\\ / = …) are kept: they are what makes a token code-like
    while token and unicodedata.category(token[0]).startswith("P") and token[0] not in _CODE_CHARS:
        token = token[1:]
    while token and unicodedata.category(token[-1]).startswith("P") and token[-1] not in _CODE_CHARS:
        token = token[:-1]
    return token


def text_is_allowed(text: str, *, tex: bool = False) -> bool:
    """The allow-list of the module docstring: markup / placeholders removed, every remaining token
    a non-letter, code-like or an allowed name. ``tex``: core report modules also write TeX source —
    a ``%``-prefixed line is a TeX comment (paper source, not UI text)."""
    if tex and text.lstrip().startswith("%"):
        return True
    cleaned = _MARKUP_RE.sub(" ", text)
    cleaned = _PERCENT_RE.sub(" ", cleaned)
    while True:
        reduced = _PLACEHOLDER_RE.sub(" ", cleaned)
        if reduced == cleaned:
            break
        cleaned = reduced
    for raw in cleaned.split():
        token = _strip_punctuation(raw)
        if not token or not _has_letter(token):
            continue
        if _code_like(token) or token in ALLOWED_WORDS:
            continue
        return False
    return True


def literal_text(node: ast.AST) -> str | None:
    """The static text of a literal-ish argument (module docstring); dynamic parts become ``{}``
    placeholders. ``None`` when the argument is not literal at all (a variable, ``t(...)`` …)."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = literal_text(node.left)
        right = literal_text(node.right)
        if left is None and right is None:
            return None
        return (left or "{}") + (right or "{}")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return literal_text(node.left)
    if isinstance(node, ast.IfExp):
        body = literal_text(node.body)
        orelse = literal_text(node.orelse)
        if body is None and orelse is None:
            return None
        return " ".join(part for part in (body, orelse) if part is not None)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return literal_text(node.func.value)
    return None


def _dotted(node: ast.AST) -> str | None:
    """``a.b.c`` of a Name / Attribute chain (``None`` for anything else)."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _terminal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


class _FileChecker(ast.NodeVisitor):
    """Sinks of one file. ``kind`` is ``cli``, ``server`` or ``core`` (report builders only)."""

    def __init__(self, path: str, source: str, kind: str) -> None:
        self.path = path
        self.lines = source.splitlines()
        self.kind = kind
        self.violations: list[Violation] = []
        self.rich_names: dict[str, str] = {}
        self.rich_modules: dict[str, str] = {}
        self.scopes: list[dict[str, set[str]]] = [{}]
        self.exempt: list[bool] = []
        tree = ast.parse(source, filename=path)
        self._imports(tree)
        self._bindings(tree, self.scopes[0])
        self.visit(tree)

    # --- rich imports ---------------------------------------------------------------------------
    def _imports(self, tree: ast.Module) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "rich":
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in RICH_CLASSES:
                        self.rich_names[local] = alias.name
                    elif node.module == "rich":
                        self.rich_modules[local] = f"rich.{alias.name}"
                    else:
                        self.rich_modules[local] = node.module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "rich":
                        self.rich_modules[alias.asname or alias.name.split(".")[0]] = alias.name

    def _rich_class(self, node: ast.AST) -> str | None:
        """The Rich class a Name / Attribute refers to (``Text``, ``rich.text.Text``, ``text.Text``)."""
        if isinstance(node, ast.Name):
            return self.rich_names.get(node.id)
        dotted = _dotted(node)
        if dotted is None:
            return None
        head, _, tail = dotted.rpartition(".")
        if tail not in RICH_CLASSES or not head:
            return None
        module = self.rich_modules.get(head.split(".")[0])
        if module is None:
            return None
        full = f"{module}.{head.split('.', 1)[1]}" if "." in head else module
        if full in (f"rich.{tail.lower()}", "rich") or full.startswith(f"rich.{tail.lower()}"):
            return tail
        return None

    # --- receivers built in the same function ----------------------------------------------------
    @staticmethod
    def _scope_nodes(body: ast.AST) -> Iterator[ast.AST]:
        """Nodes of one scope (nested functions and classes have their own)."""
        for child in ast.iter_child_nodes(body):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            yield child
            yield from _FileChecker._scope_nodes(child)

    def _bindings(self, body: ast.AST, scope: dict[str, set[str]]) -> None:
        for node in self._scope_nodes(body):
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            if value is None or not isinstance(value, ast.Call):
                continue
            kind = self._rich_class(value.func)
            if kind is None and isinstance(value.func, ast.Attribute) and value.func.attr == "assemble":
                kind = self._rich_class(value.func.value)
            if kind not in ("Text", "Table"):
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    scope.setdefault(kind, set()).add(target.id)

    def _receiver_kind(self, node: ast.AST, heuristic: frozenset[str]) -> str | None:
        """``Text`` / ``Table`` when the receiver is one built in an enclosing scope or its name is
        in the heuristic set."""
        name = _terminal(node)
        if name is None:
            return None
        for scope in reversed(self.scopes):
            for kind in ("Text", "Table"):
                if name in scope.get(kind, set()):
                    return kind
        if name in heuristic:
            return "Text" if heuristic is TEXT_NAMES else "Table"
        return None

    # --- reporting -------------------------------------------------------------------------------
    def _pragma_on_lines(self, linenos: range) -> bool | None:
        """``True``: an allowing pragma with a reason; ``False``: a pragma without one; ``None``: none."""
        seen = False
        for lineno in linenos:
            line = self.lines[lineno - 1] if lineno <= len(self.lines) else ""
            match = _PRAGMA_RE.search(line)
            if match is None:
                continue
            reason = match.group(1).strip()
            if reason.startswith(("—", "--", "-")) and reason.lstrip("—- ").strip():
                return True
            seen = True
        return False if seen else None

    def _pragma(self, *nodes: ast.AST) -> bool | None:
        for node in nodes:
            result = self._pragma_on_lines(range(node.lineno, getattr(node, "end_lineno", node.lineno) + 1))
            if result is not None:
                return result
        return None

    def _report(self, sink: str, arg: ast.AST, call: ast.AST) -> None:
        text = literal_text(arg)
        if text is None or text_is_allowed(text, tex=self.kind == "core"):
            return
        if any(self.exempt):
            return
        pragma = self._pragma(arg, call)
        if pragma is True:
            return
        if pragma is False:
            self.violations.append(
                Violation(self.path, arg.lineno, "pragma", "# i18n: allow without a reason")
            )
            return
        self.violations.append(Violation(self.path, arg.lineno, sink, text))

    # --- visitors --------------------------------------------------------------------------------
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        scope: dict[str, set[str]] = {}
        self._bindings(node, scope)
        self.scopes.append(scope)
        # a pragma on the def line exempts the sinks of the whole function (prompt-input builders:
        # their English text goes to the model, not to the user — plan §5.13)
        pragma = self._pragma_on_lines(range(node.lineno, node.lineno + 1))
        if pragma is False:
            self.violations.append(
                Violation(self.path, node.lineno, "pragma", "# i18n: allow without a reason")
            )
        self.exempt.append(pragma is True)
        self.generic_visit(node)
        self.exempt.pop()
        self.scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Dict(self, node: ast.Dict) -> None:
        if self.kind == "server":
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if keys & MESSAGE_KEYS and "code" not in keys:
                for key, value in zip(node.keys, node.values, strict=True):
                    if (
                        isinstance(key, ast.Constant)
                        and key.value in MESSAGE_KEYS
                        and literal_text(value) is not None
                    ):
                        self._report(f"dict.{key.value}", value, node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        args = node.args
        if self.kind in ("cli", "server"):
            self._cli_server_call(node, func, args)
        if self.kind == "core":
            self._core_call(node, func, args)
        self.generic_visit(node)

    def _cli_server_call(self, node: ast.Call, func: ast.expr, args: list[ast.expr]) -> None:
        if isinstance(func, ast.Name):
            if func.id == "print":
                for arg in args:
                    self._report("print", arg, node)
            else:
                self._rich_call(node, func, args, self._rich_class(func))
            return
        if not isinstance(func, ast.Attribute):
            return
        attr = func.attr
        receiver = func.value
        terminal = _terminal(receiver)
        dotted = _dotted(receiver)
        if attr in ("text", "note") and terminal == "state" and args:
            self._report(f"state.{attr}", args[0], node)
        elif attr == "print" and terminal in ("state", "console", "err"):
            for arg in args:
                self._report(f"{terminal}.print", arg, node)
        elif attr == "rule" and terminal == "console" and args:
            self._report("console.rule", args[0], node)
        elif dotted in ("typer", "click") or (dotted or "").startswith(("typer.", "click.")):
            if attr in ("echo", "secho", "confirm", "prompt", "BadParameter") and args:
                self._report(f"{dotted}.{attr}", args[0], node)
        rich = self._rich_class(func)
        if rich is None and attr == "assemble" and self._rich_class(receiver) == "Text":
            for arg in args:
                first = arg.elts[0] if isinstance(arg, ast.Tuple) and arg.elts else arg
                self._report("Text.assemble", first, node)
        elif attr == "ask" and self._rich_class(receiver) in ("Prompt", "Confirm") and args:
            self._report(f"{self._rich_class(receiver)}.ask", args[0], node)
        elif attr == "append" and self._receiver_kind(receiver, TEXT_NAMES) == "Text" and args:
            self._report("Text.append", args[0], node)
        elif attr in ("add_column", "add_row") and self._receiver_kind(receiver, TABLE_NAMES) == "Table":
            for arg in args:
                self._report(f"Table.{attr}", arg, node)
        self._rich_call(node, func, args, rich)

    def _rich_call(self, node: ast.Call, func: ast.expr, args: list[ast.expr], rich: str | None) -> None:
        """Rich constructors: ``Text(arg0)``, ``Table(title=, caption=)``, ``Panel(arg0, title=,
        subtitle=)``, ``Rule(arg0)``."""
        if rich == "Text" and args:
            self._report("Text", args[0], node)
        elif rich == "Table":
            for keyword in node.keywords:
                if keyword.arg in ("title", "caption"):
                    self._report(f"Table({keyword.arg}=)", keyword.value, node)
        elif rich == "Panel":
            if args:
                self._report("Panel", args[0], node)
            for keyword in node.keywords:
                if keyword.arg in ("title", "subtitle"):
                    self._report(f"Panel({keyword.arg}=)", keyword.value, node)
        elif rich == "Rule" and args:
            self._report("Rule", args[0], node)

    def _core_call(self, node: ast.Call, func: ast.expr, args: list[ast.expr]) -> None:
        if not isinstance(func, ast.Attribute):
            return
        attr = func.attr
        name = _terminal(func.value)
        if attr == "append" and name in REPORT_LIST_NAMES and args:
            self._report(f"{name}.append", args[0], node)
        elif attr == "extend" and name in REPORT_LIST_NAMES and args:
            if isinstance(args[0], (ast.List, ast.Tuple)):
                for element in args[0].elts:
                    self._report(f"{name}.extend", element, node)
        elif attr == "write" and args:
            self._report("fh.write", args[0], node)


def _imports_i18n(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "orange_core.i18n":
            if any(alias.name in ("t", "error_message") for alias in node.names):
                return True
    return False


def _excluded(path: Path) -> bool:
    if "__pycache__" in path.parts or "tests" in path.parts:
        return True
    name = path.name
    return name.startswith(("test_", "testing")) or name.endswith("_test.py") or name == "conftest.py"


def iter_files(root: Path) -> Iterator[tuple[Path, str]]:
    """``(path, kind)`` of every file in scope (module docstring)."""
    for rel, kind in ((CLI_PACKAGE, "cli"), (SERVER_PACKAGE, "server"), (CORE_PACKAGE, "core")):
        base = root / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if _excluded(path.relative_to(root)):
                continue
            if kind == "core":
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"))
                except (OSError, SyntaxError):
                    continue
                if not _imports_i18n(tree):
                    continue
            yield path, kind


def check_file(path: Path, kind: str, root: Path) -> list[Violation]:
    source = path.read_text(encoding="utf-8")
    rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
    return _FileChecker(rel, source, kind).violations


def run(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for path, kind in iter_files(root):
        violations.extend(check_file(path, kind, root))
    return violations


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)"
    )
    parser.add_argument("--json", type=Path, default=None, help="write the violations as JSON to this file")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not (root / "packages").is_dir():
        print(f"check_ui_strings: {root} is not a repository root (no packages/)", file=sys.stderr)
        return 2
    violations = run(root)
    if args.json is not None:
        args.json.write_text(
            json.dumps(
                [{"path": v.path, "line": v.line, "sink": v.sink, "text": v.text} for v in violations],
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for v in violations:
            print(f"::error file={v.path},line={v.line},title=hard-coded UI string::{_gh_escape(str(v))}")
    if violations:
        print(f"check_ui_strings: {len(violations)} hard-coded user-facing string(s):", file=sys.stderr)
        for v in violations:
            print(f"  {v}", file=sys.stderr)
        return 1
    print("check_ui_strings: OK (no hard-coded user-facing strings in the CLI / server / core reports)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
