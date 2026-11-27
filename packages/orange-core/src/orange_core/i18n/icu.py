"""A small ICU MessageFormat subset: parser + formatter (plan §5.13).

Supported syntax (same output as FormatJS ``intl-messageformat``, which the web client uses with
the same catalogs, and as ICU4J for this subset):

* ``{name}`` — the argument as text (``str(value)``, no digit grouping — same as FormatJS);
* ``{n, number}``, ``{n, number, integer}``, ``{n, number, percent}`` — at most 3 fraction digits
  (0 for ``integer`` / ``percent``), ties rounded away from zero like ``Intl.NumberFormat``
  (``halfExpand``): 2.5 → 3, 0.125 as percent → 13%;
* ``{n, plural, [offset:K] =0 {…} one {…} other {…}}`` — ``#`` *directly* inside a case is the
  (offset) number; exact ``=N`` cases win over categories; ``other`` is required. Plural categories:
  English-style (``one`` for exactly 1) by default, ``other`` only for zh/ja/ko and similar.
  A ``#`` inside a ``select`` (or any other argument) nested in a plural case is literal text, as
  in ICU4J and FormatJS — put the plural innermost if the number is wanted there;
* ``{x, select, a {…} b {…} other {…}}`` — ``other`` is required;
* nesting of all of the above;
* apostrophe quoting: ``''`` is a literal ``'``; ``'{``…``'`` quotes syntax characters (``{``,
  ``}``, and ``#`` directly inside plural cases) up to the next single ``'``; any other ``'`` is
  literal (so ``don't`` and ``'|'`` need no escaping).

Argument names are identifiers (``[A-Za-z_][A-Za-z0-9_]*``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Any, Literal

__all__ = [
    "Arg",
    "ICUSyntaxError",
    "MissingArgument",
    "NumberArg",
    "PluralArg",
    "Pound",
    "SelectArg",
    "argument_names",
    "format_message",
    "format_number",
    "parse",
    "plural_category",
    "validate",
]

PLURAL_KEYWORDS = frozenset({"zero", "one", "two", "few", "many", "other"})
_NUMBER_STYLES = frozenset({"integer", "percent"})
_MAX_DEPTH = 16
_NO_PLURAL_LANGS = frozenset({"zh", "ja", "ko", "vi", "th", "id", "ms", "lo", "my", "yue"})


class ICUSyntaxError(ValueError):
    """Malformed message pattern; ``position`` is the 0-based character offset."""

    def __init__(self, message: str, pattern: str, position: int):
        super().__init__(f"{message} at position {position} in {pattern!r}")
        self.reason = message
        self.pattern = pattern
        self.position = position


class MissingArgument(KeyError):
    """A placeholder had no value."""


@dataclass(frozen=True)
class Arg:
    name: str


@dataclass(frozen=True)
class NumberArg:
    name: str
    style: str | None = None


@dataclass(frozen=True)
class PluralArg:
    name: str
    offset: int
    options: tuple[tuple[str, tuple[Node, ...]], ...]


@dataclass(frozen=True)
class SelectArg:
    name: str
    options: tuple[tuple[str, tuple[Node, ...]], ...]


@dataclass(frozen=True)
class Pound:
    pass


Node = str | Arg | NumberArg | PluralArg | SelectArg | Pound

_POUND = Pound()


# ============================================================================================
# parser
# ============================================================================================


def _is_ident_start(ch: str) -> bool:
    return ch.isascii() and (ch.isalpha() or ch == "_")


def _is_ident_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


class _Parser:
    def __init__(self, pattern: str) -> None:
        self.s = pattern
        self.i = 0

    def error(self, reason: str, pos: int | None = None) -> ICUSyntaxError:
        return ICUSyntaxError(reason, self.s, self.i if pos is None else pos)

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def skip_ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def expect(self, ch: str) -> None:
        if self.peek() != ch:
            found = repr(self.peek()) if self.peek() else "end of message"
            raise self.error(f"expected {ch!r} but found {found}")
        self.i += 1

    def ident(self, what: str) -> str:
        start = self.i
        if not _is_ident_start(self.peek()):
            raise self.error(f"expected {what}")
        while self.i < len(self.s) and _is_ident_char(self.s[self.i]):
            self.i += 1
        return self.s[start : self.i]

    def parse(self) -> tuple[Node, ...]:
        nodes = self.message(in_plural=False, depth=0)
        if self.i < len(self.s):
            raise self.error("unmatched '}'")
        return nodes

    def message(self, *, in_plural: bool, depth: int) -> tuple[Node, ...]:
        s = self.s
        nodes: list[Node] = []
        buf: list[str] = []

        def flush() -> None:
            if buf:
                nodes.append("".join(buf))
                buf.clear()

        while self.i < len(s):
            ch = s[self.i]
            if ch == "'":
                nxt = s[self.i + 1] if self.i + 1 < len(s) else ""
                if nxt == "'":
                    buf.append("'")
                    self.i += 2
                elif nxt in ("{", "}") or (nxt == "#" and in_plural):
                    self.i += 1  # opening quote
                    while self.i < len(s):
                        if s[self.i] == "'":
                            if self.i + 1 < len(s) and s[self.i + 1] == "'":
                                buf.append("'")
                                self.i += 2
                                continue
                            self.i += 1  # closing quote
                            break
                        buf.append(s[self.i])
                        self.i += 1
                else:
                    buf.append("'")
                    self.i += 1
            elif ch == "{":
                flush()
                nodes.append(self.argument(depth=depth))
            elif ch == "}":
                break
            elif ch == "#" and in_plural:
                flush()
                nodes.append(_POUND)
                self.i += 1
            else:
                buf.append(ch)
                self.i += 1
        flush()
        return tuple(nodes)

    def argument(self, *, depth: int) -> Node:
        if depth >= _MAX_DEPTH:
            raise self.error("messages nested too deeply")
        self.expect("{")
        self.skip_ws()
        name = self.ident("an argument name")
        self.skip_ws()
        if self.peek() == "}":
            self.i += 1
            return Arg(name)
        self.expect(",")
        self.skip_ws()
        type_pos = self.i
        kind = self.ident("an argument type (number, plural, select)")
        self.skip_ws()
        if kind == "number":
            if self.peek() == "}":
                self.i += 1
                return NumberArg(name)
            self.expect(",")
            self.skip_ws()
            style_pos = self.i
            style = self.ident("a number style (integer, percent)")
            if style not in _NUMBER_STYLES:
                raise self.error(f"unsupported number style {style!r}", style_pos)
            self.skip_ws()
            self.expect("}")
            return NumberArg(name, style)
        if kind not in ("plural", "select"):
            raise self.error(f"unsupported argument type {kind!r}", type_pos)
        self.expect(",")
        self.skip_ws()
        offset = 0
        if kind == "plural" and self.s.startswith("offset:", self.i):
            self.i += len("offset:")
            self.skip_ws()
            start = self.i
            while self.peek().isdigit():
                self.i += 1
            if start == self.i:
                raise self.error("expected an integer offset")
            offset = int(self.s[start : self.i])
        options: dict[str, tuple[Node, ...]] = {}
        while True:
            self.skip_ws()
            if self.peek() == "}":
                self.i += 1
                break
            if not self.peek():
                raise self.error(f"unterminated {kind} argument")
            sel_pos = self.i
            selector = self.selector(kind)
            if kind == "plural" and not selector.startswith("=") and selector not in PLURAL_KEYWORDS:
                raise self.error(f"invalid plural category {selector!r}", sel_pos)
            if selector in options:
                raise self.error(f"duplicate case {selector!r}", sel_pos)
            self.skip_ws()
            self.expect("{")
            # ``#`` is special only directly inside plural cases (ICU4J MessagePattern / FormatJS).
            sub = self.message(in_plural=kind == "plural", depth=depth + 1)
            self.expect("}")
            options[selector] = sub
        if "other" not in options:
            raise self.error(f"{kind} argument {name!r} needs an 'other' case")
        if kind == "plural":
            return PluralArg(name, offset, tuple(options.items()))
        return SelectArg(name, tuple(options.items()))

    def selector(self, kind: str) -> str:
        start = self.i
        if kind == "plural" and self.peek() == "=":
            self.i += 1
            num_start = self.i
            while self.peek().isdigit() or self.peek() == ".":
                self.i += 1
            if num_start == self.i:
                raise self.error("expected a number after '='")
            try:
                float(self.s[num_start : self.i])
            except ValueError as exc:
                raise self.error("invalid exact-match number", num_start) from exc
            return self.s[start : self.i]
        while self.i < len(self.s) and (_is_ident_char(self.s[self.i]) or self.s[self.i] == "-"):
            self.i += 1
        if start == self.i:
            raise self.error("expected a case selector")
        return self.s[start : self.i]


@lru_cache(maxsize=4096)
def parse(pattern: str) -> tuple[Node, ...]:
    """Parse ``pattern`` into an immutable node tuple (cached); raises :class:`ICUSyntaxError`."""
    return _Parser(pattern).parse()


def validate(pattern: str) -> None:
    """Raise :class:`ICUSyntaxError` if ``pattern`` is not valid in the supported subset."""
    parse(pattern)


def _collect(nodes: tuple[Node, ...], out: set[str]) -> None:
    for node in nodes:
        if isinstance(node, Arg | NumberArg):
            out.add(node.name)
        elif isinstance(node, PluralArg | SelectArg):
            out.add(node.name)
            for _, sub in node.options:
                _collect(sub, out)


def argument_names(pattern: str) -> set[str]:
    """Names of every placeholder in ``pattern`` (including nested ones)."""
    out: set[str] = set()
    _collect(parse(pattern), out)
    return out


# ============================================================================================
# formatting
# ============================================================================================


def _language(locale: str) -> str:
    return locale.replace("_", "-").split("-")[0].lower()


def plural_category(n: float | int | Decimal, locale: str) -> str:
    """CLDR plural category (subset): ``one``/``other`` for English-like, ``other`` for zh/ja/ko…"""
    if _language(locale) in _NO_PLURAL_LANGS:
        return "other"
    return "one" if n == 1 else "other"


def _to_number(value: Any, name: str) -> int | float | Decimal:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float | Decimal):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                pass
    raise TypeError(f"argument {name!r} must be a number, got {value!r}")


def format_number(value: int | float | Decimal, style: str | None = None, locale: str = "en") -> str:
    """Locale number formatting for en / zh-CN (both: ``,`` grouping, ``.`` decimal, ≤ 3 fraction digits).

    Rounds ties away from zero (``ROUND_HALF_UP`` in :mod:`decimal` terms), which is
    ``Intl.NumberFormat``'s default ``halfExpand`` — the web client formats the same messages.
    """
    del locale  # en and zh-CN share the same symbols; kept for API stability
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return str(value)
    if style == "percent":
        scaled = Decimal(str(value)) * 100
        return f"{int(scaled.quantize(Decimal(1), rounding=ROUND_HALF_UP)):,}%"
    if style == "integer":
        return f"{int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)):,}"
    if isinstance(value, int):
        return f"{value:,}"
    dec = Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    if dec == dec.to_integral_value():
        return f"{int(dec):,}"
    text = f"{dec:,.3f}".rstrip("0").rstrip(".")
    return text


def _plain(value: Any) -> str:
    """Simple ``{x}`` arguments: like FormatJS (``String(value)``) — no digit grouping, so years and ids
    stay intact; use ``{x, number}`` for grouped numbers."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _exact_match(selector: str, number: int | float | Decimal) -> bool:
    try:
        return Decimal(selector[1:]) == Decimal(str(number))
    except ArithmeticError:  # pragma: no cover - parser already validated the number
        return False


def _format(
    nodes: tuple[Node, ...],
    args: dict[str, Any],
    locale: str,
    pound: int | float | Decimal | None,
    on_missing: str,
) -> str:
    out: list[str] = []
    for node in nodes:
        if isinstance(node, str):
            out.append(node)
            continue
        if isinstance(node, Pound):
            out.append(format_number(pound, locale=locale) if pound is not None else "#")
            continue
        if node.name not in args:
            if on_missing == "raise":
                raise MissingArgument(node.name)
            out.append("{" + node.name + "}")
            continue
        value = args[node.name]
        if isinstance(node, Arg):
            out.append(_plain(value))
        elif isinstance(node, NumberArg):
            out.append(format_number(_to_number(value, node.name), node.style, locale))
        elif isinstance(node, PluralArg):
            number = _to_number(value, node.name)
            options = dict(node.options)
            chosen = next(
                (sub for sel, sub in node.options if sel.startswith("=") and _exact_match(sel, number)), None
            )
            shifted = number - node.offset
            if chosen is None:
                chosen = options.get(plural_category(shifted, locale), options["other"])
            out.append(_format(chosen, args, locale, shifted, on_missing))
        else:  # SelectArg
            options = dict(node.options)
            key = _plain(value) if isinstance(value, bool) else str(value)
            out.append(_format(options.get(key, options["other"]), args, locale, pound, on_missing))
    return "".join(out)


def format_message(
    pattern: str,
    args: dict[str, Any] | None = None,
    locale: str = "en",
    *,
    on_missing: Literal["raise", "keep"] = "raise",
) -> str:
    """Format ``pattern`` with ``args``.

    ``on_missing="raise"`` raises :class:`MissingArgument`; ``"keep"`` leaves ``{name}`` in the output.
    Raises :class:`ICUSyntaxError` for bad patterns and ``TypeError`` for non-numeric plural/number values.
    """
    return _format(parse(pattern), dict(args or {}), locale, None, on_missing)
