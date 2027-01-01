"""One key of the user's ``paper.toml`` (or ``template.toml``) changed, every other byte kept
(``docs/dev/WRITING.md`` §1).

The file is the user's: comments, order and spelling stay as they are. The TOML parser of Python finds the
places and compares the result, so a file in a form this module does not understand is refused, never harmed.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from typing import Any

import tomli_w

from orange_core.papers.errors import TomlNotEditable

__all__ = ["set_value"]


Value = str | int | list[str]


def set_value(text: str, table: str | None, key: str, value: Value | None, *, file: str = "paper.toml") -> str:
    """``text`` of ``file`` with ``key`` of ``[table]`` (``None``: a top-level key) set to ``value``; ``None`` removes it."""
    where = (table, key) if table else (key,)
    old = tomllib.loads(text)
    have: Any = old.get(table) if table else old
    have = have if isinstance(have, dict) else {}
    if have.get(key) == value:  # also: removed and not there
        return text
    wanted = old | {table: {k: v for k, v in have.items() if k != key}} if table else {k: v for k, v in old.items() if k != key}
    if value is not None:
        (wanted[table] if table else wanted)[key] = value
    elif table and not wanted[table]:
        del wanted[table]
    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    new = "".join(_edited(lines, where, value, last=bool(table) and value is None and len(have) == 1))
    try:
        same = tomllib.loads(new) == wanted
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        line = (f"[{table}] " if table else "") + (key if value is None else f"{key} = {_toml(value)}")
        raise TomlNotEditable(
            f"cannot change {line} in {file}",
            details={"file": file, "line": line, "action": "remove" if value is None else "set"},
        )
    return new


def _toml(value: Value) -> str:
    if isinstance(value, list):
        return f"[{', '.join(map(_toml, value))}]"
    return tomli_w.dumps({"x": value}).removeprefix("x = ").rstrip("\n")


def _edited(lines: list[str], where: tuple[str, ...], value: Value | None, *, last: bool) -> list[str]:
    """``last``: the key is the only one of its table, whose header goes with it."""
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    header, end = None, 0
    for path, first, after in _statements(lines):
        if path == where:
            if value is None:
                gone = set(range(first, after))
                if last and header is not None:
                    gone.add(header)
                    alone = header == first - 1 and not "".join(lines[after : after + 1]).strip()
                    if alone and header and not lines[header - 1].strip():
                        gone.add(header - 1)  # the empty line that sets a new table apart
                return [line for n, line in enumerate(lines) if n not in gone]
            return [*lines[:first], _replaced("".join(lines[first:after]), value, newline), *lines[after:]]
        if path[:-1] == where[:-1]:  # the table itself (its header ends in "") or a key of it: a new one goes behind
            header, end = (first if path[-1] == "" else header), after
    if value is None:
        return lines
    added = f"{where[-1]} = {_toml(value)}{newline}"
    if end and not lines[end - 1].endswith("\n"):
        lines = [*lines[:end - 1], lines[end - 1] + newline]
    if end or len(where) == 1:
        return [*lines[:end], added, *lines[end:]]
    closed = [] if not lines or lines[-1].endswith("\n") else [newline]
    return [*lines, *closed, newline, f"[{where[0]}]{newline}", added]


def _statements(lines: list[str]) -> Iterator[tuple[tuple[str, ...], int, int]]:
    """``(path of the key, first line, line behind it)`` of every key and of every table header, whose path
    ends in ``""``. A value over several lines is read until the parser takes it."""
    table: tuple[str, ...] = ()
    n = 0
    while n < len(lines):
        start = n
        n += 1
        if not lines[start].strip() or lines[start].lstrip().startswith("#"):
            continue
        for stop in range(n, len(lines) + 1):
            try:
                found = tomllib.loads("".join(lines[start:stop]))
            except tomllib.TOMLDecodeError:
                continue
            path: tuple[str, ...] = ()
            while isinstance(found, dict) and len(found) == 1:
                name, found = next(iter(found.items()))
                path += (name,)
            if lines[start].lstrip().startswith("["):
                table = path
                path += ("",)
            else:
                path = table + path
            yield path, start, stop
            n = stop
            break


def _replaced(statement: str, value: Value, newline: str) -> str:
    """The key with the new value; what stands before it and a comment behind it stay."""
    for equals in (m.end() for m in re.finditer("=", statement)):
        rest = statement[equals:]
        try:
            old = tomllib.loads("x =" + rest)
        except tomllib.TOMLDecodeError:
            continue  # an = in the quoted name of the key
        comment = ""
        for hashed in re.finditer(r"[ \t]*#", rest):
            try:
                if tomllib.loads("x =" + rest[: hashed.start()]) == old:
                    comment = rest[hashed.start() :].rstrip("\r\n")
                    break
            except tomllib.TOMLDecodeError:
                continue  # a # inside the value
        ending = newline if statement.endswith("\n") else ""
        space = rest[: len(rest) - len(rest.lstrip(" \t"))]
        return f"{statement[:equals]}{space}{_toml(value)}{comment}{ending}"
    return statement
