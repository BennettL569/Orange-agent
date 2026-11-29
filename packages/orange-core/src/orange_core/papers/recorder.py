"""What a build read and wrote: the recorder check after every build (``docs/dev/WRITING.md`` §6).

The sanitizer is one barrier against section text that reads files; this is the second, and it does
not depend on how the source looks. TeX runs with ``-recorder``: every pass writes ``main.fls``, a
list of the files it opened (``INPUT``) and wrote (``OUTPUT``). Every pass runs through
:mod:`~orange_core.papers._texpass`, which keeps the list of each TeX pass and writes one for each
BibTeX / biber pass (the files their ``.aux`` / ``.bcf`` name, as kpathsea finds them);
XeTeX writes an XDV file that Orange converts with xdvipdfmx itself after :func:`check_xdv` read it.
:func:`check_records` accepts a build only when

* every file read lies inside the build folder or a TeX tree of the installation (``$TEXMF``,
  ``$TEXMFCNF``, ``$TEXMFROOT``, ``$OSFONTDIR`` as kpathsea expands them) or a system font folder
  (:func:`font_dirs`), or is ``/dev/null``; never the paper folder outside ``build/``, and no tree
  that is the file-system root, the home folder or one of its parents, or that contains the paper;
* every file TeX wrote lies inside the build folder and is no TeX source, recorder, bibliography or
  configuration file (``.tex``, ``.fls``, ``.bib``, ``.sty``, ``.conf`` …): a document must not rewrite
  the files of its next pass;
* every record can be read and checked: it starts with the absolute ``PWD`` of the build folder,
  reads ``main.tex``, holds only ``PWD`` / ``INPUT`` / ``OUTPUT`` lines without control characters,
  and every TeX pass that ran left one (anything else is ``invalid`` / ``missing``: fail closed).

Folders are compared by identity (device and inode), not by spelling: on a case-insensitive file
system ``~/Paper`` and ``~/paper`` are one folder, and on macOS ``/System/Volumes/Data/Users`` is
``/Users``.

A violation fails the build, and the build folder is deleted: the PDF, ``.aux``, ``.toc`` and the log
could hold what was read. It is a check after the fact — a document able to open files for writing
could forge the list —, which is why writes are refused by the sanitizer and confined to ``build/`` by
``openout_any=p``, and why the reported paths shorten the home folder to ``~`` (no user name in a
message that may reach a model).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from orange_core.papers.engine import TexEngine

__all__ = [
    "RECORD_ENV",
    "WRAPPER",
    "Violation",
    "check_records",
    "check_xdv",
    "font_dirs",
    "refusals",
    "tex_trees",
]

RECORD_ENV = "ORANGE_TEX_RECORD"
WRAPPER = Path(__file__).with_name("_texpass.py")
#: Files a document may never write (they are read again by the next pass or by BibTeX / biber;
#: ``.conf``: biber reads ``biber.conf`` from the build folder).
_REFUSED_OUTPUT_SUFFIXES = (
    ".tex", ".ltx", ".sty", ".cls", ".clo", ".cfg", ".def", ".fd", ".dtx", ".ins", ".fls", ".bib",
    ".bbl", ".bst", ".bbx", ".cbx", ".lbx", ".lua", ".fmt", ".mf", ".map", ".enc", ".cnf", ".py", ".sh",
    ".conf",
)  # fmt: skip
_ALWAYS_OK = frozenset({"/dev/null"})
_TREES: dict[tuple[str, int], tuple[Path, ...]] = {}
#: A record line with a control character (NUL from a document rewriting ``main.fls``, a newline
#: spelled otherwise) is never parsed.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

Kind = Literal["read", "write", "missing", "invalid", "special"]


@dataclass(frozen=True)
class Violation:
    kind: Kind
    """``read`` / ``write``: a file outside the rules; ``missing``: a TeX pass without its record;
    ``invalid``: a record (or the XDV file) that cannot be checked; ``special``: an XDV special that
    makes xdvipdfmx read files or change its configuration."""
    path: str
    """``read`` / ``write``: as recorded, absolute, with the home folder shortened to ``~``; otherwise
    the record and what is wrong with it, or the special's command (``pdf:fstream``)."""


_Ident = tuple[int, int]


class _Identity:
    """``(st_dev, st_ino)`` of paths, cached: containment by identity, not by spelling."""

    def __init__(self) -> None:
        self._ids: dict[str, _Ident | None] = {}
        self._chains: dict[str, frozenset[_Ident]] = {}

    def of(self, path: str) -> _Ident | None:
        if path not in self._ids:
            try:
                st = os.stat(path)
                self._ids[path] = (st.st_dev, st.st_ino)
            except (OSError, ValueError):
                self._ids[path] = None
        return self._ids[path]

    def chain(self, path: str) -> frozenset[_Ident]:
        """The identities of ``path`` and of every folder above it (those that exist)."""
        todo: list[str] = []
        p = path
        while p not in self._chains:
            todo.append(p)
            parent = os.path.dirname(p)
            if parent == p:
                self._chains[p] = frozenset()
                break
            p = parent
        for p in reversed(todo):
            parent = os.path.dirname(p)
            above = self._chains.get(parent, frozenset()) if parent != p else frozenset()
            own = self.of(p)
            self._chains[p] = above | {own} if own is not None else above
        return self._chains[path]

    def inside(self, path: str, root: _Ident | None) -> bool:
        return root is not None and root in self.chain(path)

    def contains(self, tree: str, target: str) -> bool:
        """Whether the folder ``tree`` holds ``target`` (or is it), also through another spelling of
        one of its parents: ``target``'s identity is one of ``tree``'s folders, or ``tree`` joined with
        the end of ``target``'s path is ``target`` (a firmlink, a bind mount)."""
        own = self.of(target)
        if own is None:
            return False
        if self.of(tree) in self.chain(target):
            return True
        parts = Path(target).parts[1:]
        return any(self.of(os.path.join(tree, *parts[k:])) == own for k in range(len(parts)))

    def usable_tree(self, tree: str, *, home: str, paper: str | None) -> bool:
        """A tree may not be the file-system root, the home folder or one of its parents, or hold the
        paper (``tree`` is a real path)."""
        ident = self.of(tree)
        if ident is None or os.path.dirname(tree) == tree or ident == self.of(Path(tree).anchor or os.sep):
            return False
        if self.contains(tree, home):
            return False
        return paper is None or not self.contains(tree, paper)


def _font_dir_candidates(platform: str, home: Path, environ: Mapping[str, str]) -> list[Path]:
    if platform == "darwin":
        return [
            Path("/System/Library/Fonts"),
            Path("/System/Library/AssetsV2"),
            Path("/Library/Fonts"),
            Path("/Network/Library/Fonts"),
            home / "Library" / "Fonts",
        ]
    if platform.startswith("win"):
        windir = environ.get("WINDIR") or "C:\\Windows"
        return [Path(windir) / "Fonts", home / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts"]
    return [
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        home / ".fonts",
        home / ".local" / "share" / "fonts",
    ]


def font_dirs() -> list[Path]:
    """System font folders XeTeX / LuaTeX load fonts from (they show up in the recorder file and in
    the XDV file), those that exist."""
    return [d for d in _font_dir_candidates(sys.platform, Path.home(), os.environ) if d.is_dir()]


def tex_trees(engine: TexEngine) -> tuple[Path, ...]:
    """The TeX trees of ``engine`` (real paths; cached per ``kpsewhich`` binary)."""
    from orange_core.papers.engine import tex_env

    kpse = engine.programs.get("kpsewhich")
    if not kpse:
        return ()
    try:
        key = (kpse, os.stat(kpse).st_mtime_ns)
    except OSError:
        return ()
    if key in _TREES:
        return _TREES[key]
    ids = _Identity()
    home = os.path.realpath(Path.home())
    trees: list[Path] = []
    try:
        res = subprocess.run(
            [kpse, "-expand-path=$TEXMF:$TEXMFCNF:$TEXMFROOT:$OSFONTDIR"],
            capture_output=True,
            timeout=30,
            env=tex_env(engine, None),
            check=False,
        )
        out = res.stdout.decode("utf-8", "replace").strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        out = ""
    for part in out.split(os.pathsep):
        if not part.strip():
            continue
        tree = Path(os.path.realpath(part.strip()))
        if tree.is_dir() and ids.usable_tree(str(tree), home=home, paper=None) and tree not in trees:
            trees.append(tree)
    result = tuple(trees)
    _TREES[key] = result
    return result


class _Places:
    """Where a build may read and write (``build_dir``, ``paper_dir``, trees and font folders)."""

    def __init__(
        self, *, build_dir: Path, paper_dir: Path, trees: Sequence[Path], fonts: Sequence[Path] | None
    ) -> None:
        self.ids = _Identity()
        self.build = os.path.realpath(build_dir)
        self.paper = os.path.realpath(paper_dir)
        self.home = os.path.realpath(Path.home())
        self.build_id = self.ids.of(self.build)
        self.paper_id = self.ids.of(self.paper)
        self.home_id = self.ids.of(self.home)
        self.read_ok: list[_Ident] = []
        for root in [*trees, *(font_dirs() if fonts is None else fonts)]:
            real = os.path.realpath(root)
            ident = self.ids.of(real)
            if (
                ident is not None
                and ident not in self.read_ok
                and self.ids.usable_tree(real, home=self.home, paper=self.paper)
            ):
                self.read_ok.append(ident)

    def readable(self, real: str) -> bool:
        if real in _ALWAYS_OK or self.ids.inside(real, self.build_id):
            return True
        if self.ids.inside(real, self.paper_id):
            return False
        return any(self.ids.inside(real, t) for t in self.read_ok)

    def writable(self, real: str) -> bool:
        return self.ids.inside(real, self.build_id) and not os.path.basename(real).lower().endswith(
            _REFUSED_OUTPUT_SUFFIXES
        )

    def shown(self, real: str) -> str:
        """``real`` with the home folder — in whatever spelling — shortened to ``~``."""
        p = real
        while self.home_id is not None:
            if self.ids.of(p) == self.home_id:
                real = "~" + real[len(p) :]
                break
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        return real.encode("utf-8", "surrogateescape").decode("utf-8", "replace")[:300]


def _parse_record(raw: bytes) -> tuple[str, list[tuple[str, str]]] | str:
    """``(PWD, [(kind, path), …])`` of a recorder file, or why it cannot be checked."""
    lines = raw.decode("utf-8", "surrogateescape").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return "empty"
    pwd: str | None = None
    entries: list[tuple[str, str]] = []
    for number, line in enumerate(lines, 1):
        line = line.removesuffix("\r")
        kind, sep, rest = line.partition(" ")
        if _CONTROL.search(line) or not sep or not rest:
            return f"line {number}"
        if kind == "PWD" and number == 1:
            pwd = rest
        elif kind in ("INPUT", "OUTPUT") and pwd is not None:
            entries.append((kind, rest))
        else:
            return "no PWD" if pwd is None else f"line {number}"
    assert pwd is not None
    return pwd, entries


def check_records(
    records: Sequence[Path],
    *,
    build_dir: Path,
    paper_dir: Path,
    trees: Sequence[Path],
    fonts: Sequence[Path] | None = None,
    main: str = "main.tex",
    program_records: Sequence[Path] = (),
) -> list[Violation]:
    """Every read or write of the recorder files ``records`` (TeX passes) and ``program_records``
    (BibTeX / biber passes, written by :mod:`~orange_core.papers._texpass`; they need not read
    ``main``) that breaks the rules of the module docstring (each path once), and every record that
    cannot be checked."""
    places = _Places(build_dir=build_dir, paper_dir=paper_dir, trees=trees, fonts=fonts)
    main_path = os.path.join(places.build, main)
    main_id = places.ids.of(main_path)
    found: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for record, needs_main in [*((r, True) for r in records), *((r, False) for r in program_records)]:
        try:
            parsed = _parse_record(record.read_bytes())
        except OSError:
            parsed = "unreadable"
        if isinstance(parsed, str):
            found.append(Violation("invalid", f"{record.name}: {parsed}"))
            continue
        pwd, entries = parsed
        if not os.path.isabs(pwd) or places.ids.of(os.path.realpath(pwd)) != places.build_id:
            found.append(Violation("invalid", f"{record.name}: PWD"))
            continue
        read_main = False
        for kind, path in entries:
            real = os.path.realpath(os.path.join(pwd, path))
            if kind == "INPUT" and (real == main_path or (main_id is not None and places.ids.of(real) == main_id)):
                read_main = True
            if (kind, real) in seen:
                continue
            seen.add((kind, real))
            if kind == "INPUT" and not places.readable(real):
                found.append(Violation("read", places.shown(real)))
            elif kind == "OUTPUT" and not places.writable(real):
                found.append(Violation("write", places.shown(real)))
        if needs_main and not read_main:
            found.append(Violation("invalid", f"{record.name}: {main}"))
    return found


def refusals(path: Path, *, build_dir: Path) -> list[Violation]:
    """The refusals :mod:`~orange_core.papers._texpass` recorded for a BibTeX / biber pass it did not
    run: a file name (``read``, resolved against the build folder, home shortened) or what else was
    refused (``special``: a remote or globbed data source, a ``biber.conf`` …). Unreadable: ``invalid``."""
    try:
        text = path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError:
        return [Violation("invalid", f"{path.name}: unreadable")]
    places = _Places(build_dir=build_dir, paper_dir=build_dir, trees=(), fonts=())
    out: list[Violation] = []
    for line in text.splitlines():
        kind, _, what = line.partition("\t")
        if kind == "path":
            real = os.path.realpath(os.path.join(places.build, what)) if what else what
            out.append(Violation("read", places.shown(real) or "?"))
        elif what:
            out.append(Violation("special", places.shown(what)))
    return out or [Violation("invalid", f"{path.name}: empty")]


# =====================================================================================================
# XDV: what XeTeX hands to xdvipdfmx
# =====================================================================================================


class _XdvError(ValueError):
    pass


#: ``pdf:`` specials of xdvipdfmx that read no file and change no configuration (annotations,
#: destinations, outlines, colours, transformations, forms, literal content, objects, page size).
_PDF_SPECIALS = frozenset({
    "ann", "annot", "annotation", "bann", "bannot", "beginann", "eann", "eannot", "endann",
    "link", "nolink", "dest", "names", "outline", "out", "article", "art", "bead", "thread",
    "docinfo", "docview", "obj", "object", "put", "close", "stream", "literal", "content", "code",
    "bcontent", "econtent", "bop", "eop", "pageresources",
    "bcolor", "begincolor", "bc", "ecolor", "endcolor", "ec", "scolor", "setcolor", "sc",
    "bgcolor", "bgc", "bbc", "bbg", "bgray", "begingray", "bg", "egray", "endgray", "eg",
    "btrans", "begintransform", "bt", "etrans", "endtransform", "et",
    "bxobj", "beginxobj", "bform", "exobj", "endxobj", "eform", "uxobj", "usexobj",
    "pagesize", "majorversion", "minorversion", "trailerid",
})  # fmt: skip
#: ``x:`` specials (XeTeX's graphics state); ``x:fontmapline`` / ``x:fontmapfile`` are refused.
_X_SPECIALS = frozenset({
    "gsave", "grestore", "scale", "xscale", "yscale", "rotate", "textcolor", "textcolorpush",
    "textcolorpop", "backgroundcolor", "shadow", "colorshadow",
})  # fmt: skip
_COMMAND = re.compile(r"(pdf|x|dvipdfmx):[ \t\r\n]*([A-Za-z_][A-Za-z0-9_]*)")
#: ``dvipdfmx:config`` that only sets compatibility flags (``C``), compression (``z``) or the
#: annotation margin (``g``): hyperref and l3backend write them. ``D`` (the Ghostscript command),
#: ``f`` (a map file) and the rest are refused.
_CONFIG = re.compile(r"dvipdfmx:config[ \t]+[Czg][ \t]+[0-9A-Fa-fx.]+(?:pt|bp)?[ \t\r\n]*")
#: ``pdf:image`` as graphicx (``xetex.def``) and l3backend write it: keywords and numbers, the file as
#: a literal string without escapes or parentheses, an optional dictionary of names and numbers.
_IMAGE = re.compile(
    r"pdf:image(?P<keys>[A-Za-z0-9_.+@ \t\r\n-]*)\((?P<file>[^()\\]*)\)"
    r"[ \t\r\n]*(?:<<[A-Za-z0-9_./\[\] \t\r\n+-]*>>)?[ \t\r\n]*"
)
_PAPERSIZE = re.compile(r"papersize=[0-9.]+(?:true)?[a-z]{2},[0-9.]+(?:true)?[a-z]{2}[ \t\r\n]*")
_COLOR = re.compile(r"(?:color|background)(?![A-Za-z0-9_])")
#: The DVI moves with a parameter (right, w, x, down, y, z) and its size in bytes.
_MOVES = {first + k: k + 1 for first in (143, 148, 153, 157, 162, 167) for k in range(4)}
#: A file name xdvipdfmx resolves against the build folder (no kpathsea expansion, no ``..``).
_SAFE_NAME = re.compile(r"[A-Za-z0-9_./+-]+")


def _xdv_items(data: bytes) -> Iterator[tuple[str, bytes]]:
    """``("special" | "native_font" | "font", payload)`` of an XDV file (id 7, TeX Live 2016 and
    later), checked for the structure xdvipdfmx relies on: it reads the pages backwards from the
    postamble, so every ``bop`` must point to the one before it and the postamble to the last, and
    nothing may follow the trailer."""
    n = len(data)
    pos = 0

    def take(k: int) -> int:
        nonlocal pos
        if pos + k > n:
            raise _XdvError("truncated")
        value = int.from_bytes(data[pos : pos + k], "big")
        pos += k
        return value

    def chunk(k: int) -> bytes:
        nonlocal pos
        if pos + k > n:
            raise _XdvError("truncated")
        pos += k
        return data[pos - k : pos]

    if take(1) != 247 or take(1) != 7:
        raise _XdvError("not XDV 7")
    chunk(12)
    chunk(take(1))
    last_bop = 0xFFFFFFFF  # -1: the first page has no page before it
    post = -1
    in_page = False
    while True:
        at = pos
        op = take(1)
        if 239 <= op <= 242:  # xxx1..4
            yield "special", chunk(take(op - 238))
        elif 243 <= op <= 246:  # fnt_def1..4: number, checksum, size, design size, area, name
            chunk(op - 242 + 12)
            area, length = take(1), take(1)
            yield "font", chunk(area + length) if not area else b"/" + chunk(area + length)
        elif op == 252:  # native_font_def: number, size, flags, name, index, optional values
            chunk(8)
            flags = take(2)
            if flags & ~0x7300:
                raise _XdvError("font flags")
            name = chunk(take(1))
            chunk(4 + 4 * sum(1 for bit in (0x0200, 0x1000, 0x2000, 0x4000) if flags & bit))
            yield "native_font", name
        elif op == 138:  # nop
            pass
        elif not in_page:
            if op == 139 and post < 0:  # bop: ten counts, then the previous bop
                chunk(40)
                if take(4) != last_bop:
                    raise _XdvError("page chain")
                last_bop, in_page = at, True
            elif op == 248 and post < 0:  # post: the last bop, num, den, mag, sizes, depth, pages
                if take(4) != last_bop:
                    raise _XdvError("postamble")
                chunk(24)
                post = at
            elif op == 249 and post >= 0:  # post_post: the post, the id, 4-7 bytes 223
                if take(4) != post or take(1) != 7:
                    raise _XdvError("postamble")
                rest = data[pos:]
                if not 4 <= len(rest) <= 7 or rest.strip(b"\xdf"):
                    raise _XdvError("trailer")
                return
            else:
                raise _XdvError(f"opcode {op}")
        elif op <= 127 or 171 <= op <= 234 or op in (141, 142, 147, 152, 161, 166, 250, 251):
            pass  # set_char, fnt_num, push, pop, w0, x0, y0, z0, begin / end reflect
        elif op == 140:  # eop
            in_page = False
        elif 128 <= op <= 131 or 235 <= op <= 238:  # set1..4, fnt1..4
            chunk(op - 127 if op <= 131 else op - 234)
        elif 133 <= op <= 136:  # put1..4
            chunk(op - 132)
        elif op in (132, 137):  # set_rule, put_rule
            chunk(8)
        elif op in _MOVES:  # right1..4, w1..4, x1..4, down1..4, y1..4, z1..4 (w0 … z0 above)
            chunk(_MOVES[op])
        elif op == 253:  # glyphs: width, count, (x, y) per glyph, id per glyph
            chunk(4)
            chunk(10 * take(2))
        elif op == 254:  # text and glyphs: length, UTF-16 text, then as glyphs
            chunk(2 * take(2) + 4)
            chunk(10 * take(2))
        else:
            raise _XdvError(f"opcode {op}")


def _special(text: str) -> tuple[str, str] | None:
    """``None`` (xdvipdfmx reads nothing for it), ``("file", name)`` (a picture to check) or
    ``("special", command)`` (refused). Allowed forms must start the special (after spaces): xdvipdfmx
    also skips ``%`` comments there, which never match."""
    s = text.lstrip(" \t\r\n")
    m = _COMMAND.match(s)
    if m:
        prefix, command = m.group(1), m.group(2)
        if prefix == "pdf" and command == "image":
            image = _IMAGE.fullmatch(s)
            return ("file", image.group("file")) if image else ("special", "pdf:image")
        if prefix == "pdf" and command in _PDF_SPECIALS:
            return None
        if prefix == "x" and command in _X_SPECIALS:
            return None
        if prefix == "dvipdfmx" and _CONFIG.fullmatch(s):
            return None
        return "special", f"{prefix}:{command}"
    if _COLOR.match(s) or _PAPERSIZE.fullmatch(s) or s.rstrip(" \t\r\n") == "landscape":
        return None
    head = re.match(r"[A-Za-z0-9_:=\"!.-]{1,24}", s)
    return "special", head.group(0) if head else "?"


def check_xdv(
    data: bytes,
    *,
    build_dir: Path,
    paper_dir: Path,
    trees: Sequence[Path],
    fonts: Sequence[Path] | None = None,
) -> list[Violation]:
    """What xdvipdfmx would read for the XDV file ``data`` that breaks the rules of the module
    docstring — a picture or font file outside them (``read``) —, every special that reads other files
    or configures xdvipdfmx (``special``: ``pdf:fstream``, ``pdf:mapline``, ``ps:`` …), and an XDV file
    that cannot be checked (``invalid``). Each once."""
    places = _Places(build_dir=build_dir, paper_dir=paper_dir, trees=trees, fonts=fonts)
    found: list[Violation] = []

    def add(v: Violation) -> None:
        if v not in found:
            found.append(v)

    try:
        items = list(_xdv_items(data))
    except _XdvError as exc:
        return [Violation("invalid", f"main.xdv: {exc}")]
    for kind, payload in items:
        if kind == "special":
            verdict = _special(payload.decode("latin-1"))
            if verdict is None:
                continue
            if verdict[0] == "special":
                add(Violation("special", verdict[1]))
                continue
            kind, name = "picture", verdict[1]
        else:
            name = payload.decode("utf-8", "surrogateescape")
        violation = _file_violation(places, name, kind=kind)
        if violation is not None:
            add(violation)
    return found


def _file_violation(places: _Places, name: str, *, kind: str) -> Violation | None:
    """A file xdvipdfmx opens (``picture``, ``native_font``): absolute inside the rules, or relative to
    the build folder — no ``..``, no kpathsea expansion — and present there. A TFM font name
    (``font``, ``cmr10``) is looked up in the font map and the TeX trees: it may not hold a folder
    (TeX recorded the ``.tfm`` it read)."""
    if not name or _CONTROL.search(name):
        return Violation("read", places.shown(name) or "?")
    if kind == "font":
        return (
            None if _SAFE_NAME.fullmatch(name) and "/" not in name else Violation("read", places.shown(name))
        )
    if os.path.isabs(name):
        real = os.path.realpath(name)
        return None if places.readable(real) else Violation("read", places.shown(real))
    if not _SAFE_NAME.fullmatch(name) or ".." in name.split("/") or "//" in name:
        return Violation("read", places.shown(os.path.join(places.build, name)))
    real = os.path.realpath(os.path.join(places.build, name))
    if os.path.isfile(real) and places.ids.inside(real, places.build_id):
        return None
    return Violation("read", places.shown(real))
