"""What TeX read and wrote: the recorder check after every build (``docs/dev/WRITING.md`` §6).

The sanitizer is one barrier against section text that reads files; this is the second, and it does
not depend on how the source looks. TeX runs with ``-recorder``: every pass writes ``main.fls``, a
list of the files it opened (``INPUT``) and wrote (``OUTPUT``). The list of every pass is kept
(:mod:`~orange_core.papers._texpass` for latexmk; :func:`~orange_core.papers.engine.run_build` for
plain passes) and :func:`check_records` accepts a build only when

* every file TeX read lies inside the build folder or a TeX tree of the installation (``$TEXMF``,
  ``$TEXMFCNF``, ``$TEXMFROOT``, ``$OSFONTDIR`` as kpathsea expands them) or a system font folder;
  never the paper folder outside ``build/``, and no tree that is the home folder or contains it;
* every file TeX wrote lies inside the build folder and is no TeX source, recorder, bibliography or
  configuration file (``.tex``, ``.fls``, ``.bib``, ``.sty`` …): a document must not rewrite the files
  of its next pass.

A violation fails the build, and the build folder is deleted: the PDF, ``.aux``, ``.toc`` and the log
could hold what TeX read. It is a check after the fact — a document able to open files for writing
could forge the list —, which is why writes are refused by the sanitizer and confined to ``build/`` by
``openout_any=p``, and why the reported paths shorten the home folder to ``~`` (no user name in a
message that may reach a model).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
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
    "font_dirs",
    "tex_trees",
]

RECORD_ENV = "ORANGE_TEX_RECORD"
WRAPPER = Path(__file__).with_name("_texpass.py")
#: Files a document may never write (they are read again by the next pass or by BibTeX / biber).
_REFUSED_OUTPUT_SUFFIXES = (
    ".tex", ".ltx", ".sty", ".cls", ".clo", ".cfg", ".def", ".fd", ".dtx", ".ins", ".fls", ".bib",
    ".bbl", ".bst", ".bbx", ".cbx", ".lbx", ".lua", ".fmt", ".mf", ".map", ".enc", ".cnf", ".py", ".sh",
)  # fmt: skip
_ALWAYS_OK = frozenset({"/dev/null"})
_TREES: dict[tuple[str, int], tuple[Path, ...]] = {}


@dataclass(frozen=True)
class Violation:
    kind: Literal["read", "write", "missing"]
    path: str
    """As recorded, absolute, with the home folder shortened to ``~``."""


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def font_dirs() -> list[Path]:
    """System font folders XeTeX / LuaTeX load fonts from (they show up in the recorder file)."""
    home = Path.home()
    if sys.platform == "darwin":
        dirs = [
            Path("/System/Library/Fonts"),
            Path("/System/Library/AssetsV2"),
            Path("/Library/Fonts"),
            Path("/Network/Library/Fonts"),
            home / "Library" / "Fonts",
        ]
    elif sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR") or "C:\\Windows"
        dirs = [Path(windir) / "Fonts", home / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts"]
    else:
        dirs = [
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            home / ".fonts",
            home / ".local" / "share" / "fonts",
        ]
    return [d for d in dirs if d.is_dir()]


def _usable_tree(tree: Path, home: Path) -> bool:
    """A tree may not be the file system root, the home folder or one of its parents."""
    return tree != Path(tree.anchor) and not _inside(home, tree)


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
    home = Path(os.path.realpath(Path.home()))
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
        if tree.is_dir() and _usable_tree(tree, home) and tree not in trees:
            trees.append(tree)
    result = tuple(trees)
    _TREES[key] = result
    return result


def _shown(path: str) -> str:
    home = os.path.realpath(Path.home())
    if path == home or path.startswith(home + os.sep):
        path = "~" + path[len(home) :]
    return path[:300]


def _entries(text: str) -> Iterable[tuple[str, str, str | None]]:
    """``(kind, path, pwd)`` of every ``INPUT`` / ``OUTPUT`` line of a recorder file."""
    pwd: str | None = None
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "PWD":
            pwd = rest
        elif kind in ("INPUT", "OUTPUT") and rest:
            yield kind, rest, pwd


def check_records(
    records: Sequence[Path],
    *,
    build_dir: Path,
    paper_dir: Path,
    trees: Sequence[Path],
    fonts: Sequence[Path] | None = None,
) -> list[Violation]:
    """Every read or write of the recorder files ``records`` that breaks the rules of the module
    docstring (each path once)."""
    build = Path(os.path.realpath(build_dir))
    paper = Path(os.path.realpath(paper_dir))
    home = Path(os.path.realpath(Path.home()))
    read_ok = [Path(os.path.realpath(t)) for t in trees] + [
        Path(os.path.realpath(f)) for f in (font_dirs() if fonts is None else fonts)
    ]
    read_ok = [t for t in read_ok if _usable_tree(t, home) and not _inside(paper, t)]
    found: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for record in records:
        try:
            raw = record.read_bytes()
        except OSError:
            continue
        for kind, path, pwd in _entries(raw.decode("utf-8", "replace")):
            base = pwd or str(build)
            real = os.path.realpath(os.path.join(base, path))
            if (kind, real) in seen:
                continue
            seen.add((kind, real))
            resolved = Path(real)
            if kind == "INPUT":
                if real in _ALWAYS_OK or _inside(resolved, build):
                    continue
                if not _inside(resolved, paper) and any(_inside(resolved, t) for t in read_ok):
                    continue
                found.append(Violation("read", _shown(real)))
            else:
                if _inside(resolved, build) and not resolved.name.lower().endswith(_REFUSED_OUTPUT_SUFFIXES):
                    continue
                found.append(Violation("write", _shown(real)))
    return found
