"""The recorder check (``docs/dev/WRITING.md`` §6): the rules of :func:`check_records`, the XDV file
xdvipdfmx converts (:func:`check_xdv`), the BibTeX / biber passes (:mod:`~orange_core.papers._texpass`),
how :func:`compile_build` fails closed, and real builds that try to read outside (skipped without TeX
Live). The basic rules and the pdfLaTeX builds are in ``test_tex_build.py``."""

from __future__ import annotations

import hashlib
import os
import struct
import sys
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.papers import PaperNotFound, PaperService, _texpass
from orange_core.papers import recorder as recorder_mod
from orange_core.papers.engine import RunOutcome, TexEngine, build_argv, discover_engine, run_build
from orange_core.papers.figures import write_provenance
from orange_core.papers.recorder import Violation, check_records, check_xdv, font_dirs, tex_trees
from orange_core.workspace import Workspace

needs_tex = pytest.mark.needs_tex
needs_xetex = pytest.mark.needs_tex("xelatex")


def _pairs(found: list[Violation]) -> list[tuple[str, str]]:
    return [(v.kind, v.path) for v in found]


def _record(path: Path, text: str | bytes) -> Path:
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    return path


def _paper(root: Path) -> tuple[Path, Path]:
    paper = root / "paper"
    build = paper / "build"
    build.mkdir(parents=True)
    (build / "main.tex").write_text("x", encoding="utf-8")
    (paper / "paper.toml").write_text("secret", encoding="utf-8")
    return paper, build


# =====================================================================================================
# trees that are too broad, whole folders, real paths, written files
# =====================================================================================================


def _fake_kpsewhich(tmp_path: Path, trees: list[Path]) -> TexEngine:
    script = tmp_path / "bin" / "kpsewhich"
    script.parent.mkdir(exist_ok=True)
    script.write_text(f"#!/bin/sh\necho '{os.pathsep.join(str(t) for t in trees)}'\n", encoding="utf-8")
    script.chmod(0o755)
    recorder_mod._TREES.clear()
    return TexEngine(kind="texlive", programs={"kpsewhich": str(script)})


@pytest.mark.skipif(sys.platform.startswith("win"), reason="a shell script as kpsewhich")
def test_tex_trees_drop_the_root_the_home_folder_and_its_parents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = tmp_path / "texlive" / "2026"
    good.mkdir(parents=True)
    # no home folder at all: only the root rule can drop "/"
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    assert tex_trees(_fake_kpsewhich(tmp_path, [Path("/"), good])) == (good.resolve(),)
    home = tmp_path / "u" / "home"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    engine = _fake_kpsewhich(tmp_path, [home, home.parent, good, home / "texmf"])
    (home / "texmf").mkdir()
    assert tex_trees(engine) == (good.resolve(), (home / "texmf").resolve())  # inside home is fine


def test_a_tree_that_is_the_home_folder_or_a_parent_allows_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The paper lies outside these trees: only the home rule can drop them."""
    home = tmp_path / "a" / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id").write_text("k", encoding="utf-8")
    (tmp_path / "a" / "other.txt").write_text("s", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    paper, build = _paper(tmp_path / "b")
    record = _record(
        tmp_path / "p.fls",
        f"PWD {build}\nINPUT main.tex\nINPUT {home}/.ssh/id\nINPUT {tmp_path}/a/other.txt\n",
    )
    for tree in (home, home.parent):
        found = check_records([record], build_dir=build, paper_dir=paper, trees=[tree], fonts=[])
        assert _pairs(found) == [("read", "~/.ssh/id"), ("read", str((tmp_path / "a/other.txt").resolve()))]
    ok = check_records([record], build_dir=build, paper_dir=paper, trees=[home / ".ssh"], fonts=[])
    assert _pairs(ok) == [("read", str((tmp_path / "a/other.txt").resolve()))]  # a folder inside home is a tree


def test_a_tree_that_holds_the_paper_allows_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside the home folder (HOME does not exist): only the paper rule can drop the tree."""
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    paper, build = _paper(tmp_path / "work")
    (tmp_path / "work" / "other.txt").write_text("s", encoding="utf-8")
    record = _record(tmp_path / "p.fls", f"PWD {build}\nINPUT main.tex\nINPUT ../../other.txt\n")
    found = check_records([record], build_dir=build, paper_dir=paper, trees=[tmp_path / "work"], fonts=[])
    assert _pairs(found) == [("read", str((tmp_path / "work" / "other.txt").resolve()))]


def test_containment_is_by_whole_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``/a/b`` does not hold ``/a/bc``: ``build`` vs ``build2``, ``texlive`` vs ``texlive-evil``."""
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    paper, build = _paper(tmp_path)
    for rel in ("build2/x.txt", "../texlive/ok.sty", "../texlive-evil/x.sty"):
        target = (paper / rel).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
    record = _record(
        tmp_path / "p.fls",
        f"PWD {build}\nINPUT main.tex\nINPUT ../build2/x.txt\nINPUT {tmp_path}/texlive/ok.sty\n"
        f"INPUT {tmp_path}/texlive-evil/x.sty\nOUTPUT ../build2/y.txt\nOUTPUT main.pdf\n",
    )
    found = check_records([record], build_dir=build, paper_dir=paper, trees=[tmp_path / "texlive"], fonts=[])
    real = tmp_path.resolve()
    assert _pairs(found) == [
        ("read", f"{real}/paper/build2/x.txt"),
        ("read", f"{real}/texlive-evil/x.sty"),
        ("write", f"{real}/paper/build2/y.txt"),
    ]


def test_paths_are_judged_by_their_real_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tree given through a link is its real folder; a link inside a tree that leads out of it is
    outside; a build or paper folder given through a link is the real one."""
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    real_paper, real_build = _paper(tmp_path / "real")
    tree = tmp_path / "texlive"
    (tree / "tex").mkdir(parents=True)
    (tree / "tex" / "a.sty").write_text("x", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("s", encoding="utf-8")
    (tree / "tex" / "leak.sty").symlink_to(tmp_path / "secret.txt")
    (tmp_path / "tree-link").symlink_to(tree)
    (tmp_path / "paper-link").symlink_to(real_paper)
    paper, build = tmp_path / "paper-link", tmp_path / "paper-link" / "build"
    record = _record(
        tmp_path / "p.fls",
        f"PWD {real_build}\nINPUT main.tex\nINPUT {tree}/tex/a.sty\nINPUT {tmp_path}/tree-link/tex/a.sty\n"
        f"INPUT {tree}/tex/leak.sty\nINPUT {real_paper}/paper.toml\nOUTPUT main.pdf\n",
    )
    found = check_records([record], build_dir=build, paper_dir=paper, trees=[tmp_path / "tree-link"], fonts=[])
    secret = str((tmp_path / "secret.txt").resolve())
    assert _pairs(found) == [("read", secret), ("read", str((real_paper / "paper.toml").resolve()))]


@pytest.mark.parametrize(
    "name",
    [f"x{suffix}" for suffix in recorder_mod._REFUSED_OUTPUT_SUFFIXES]
    + ["MAIN.TEX", "x.Bib", "Refs.BST", "biber.conf", "orange-values.TeX"],
)
def test_a_document_never_writes_the_input_of_a_later_pass(tmp_path: Path, name: str) -> None:
    paper, build = _paper(tmp_path)
    record = _record(tmp_path / "p.fls", f"PWD {build}\nINPUT main.tex\nOUTPUT {name}\nOUTPUT main.pdf\n")
    found = check_records([record], build_dir=build, paper_dir=paper, trees=[], fonts=[])
    assert [(v.kind, Path(v.path).name) for v in found] == [("write", name)]


def test_font_folders_per_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path("/h")
    assert recorder_mod._font_dir_candidates("darwin", home, {}) == [
        Path("/System/Library/Fonts"), Path("/System/Library/AssetsV2"), Path("/Library/Fonts"),
        Path("/Network/Library/Fonts"), Path("/h/Library/Fonts"),
    ]  # fmt: skip
    assert recorder_mod._font_dir_candidates("linux", home, {}) == [
        Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path("/h/.fonts"), Path("/h/.local/share/fonts"),
    ]  # fmt: skip
    assert recorder_mod._font_dir_candidates("win32", home, {"WINDIR": "D:\\Win"}) == [
        Path("D:\\Win") / "Fonts", home / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts",
    ]  # fmt: skip
    assert all(d.is_dir() for d in font_dirs())
    # fonts=None: the system font folders
    fonts = tmp_path / "sysfonts"
    fonts.mkdir()
    (fonts / "f.otf").write_text("x", encoding="utf-8")
    monkeypatch.setattr(recorder_mod, "font_dirs", lambda: [fonts])
    paper, build = _paper(tmp_path / "p")
    record = _record(tmp_path / "p.fls", f"PWD {build}\nINPUT main.tex\nINPUT {fonts}/f.otf\n")
    assert check_records([record], build_dir=build, paper_dir=paper, trees=[]) == []
    assert check_records([record], build_dir=build, paper_dir=paper, trees=[], fonts=[]) != []


# =====================================================================================================
# records that cannot be checked fail closed
# =====================================================================================================


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (b"", "empty"),
        (b"PWD {build}\n", "main.tex"),
        (b"PWD .\nINPUT main.tex\nINPUT secret.txt\n", "PWD"),
        (b"INPUT main.tex\nINPUT /etc/hosts\n", "no PWD"),
        (b"PWD {other}\nINPUT main.tex\n", "PWD"),
        (b"PWD {build}\nINPUT main.tex\nREAD /etc/hosts\n", "line 3"),
        (b"PWD {build}\nINPUT main.tex\n\x00\x00\x00INPUT /etc/hosts\n", "line 3"),
        (b"PWD {build}\nINPUT main.tex\nINPUT x\x00\x00\x00INPUT /etc/hosts\n", "line 3"),
        (b"PWD {build}\nINPUT main.tex\nPWD /\nINPUT etc/hosts\n", "line 3"),
        (b"PWD {build}\nINPUT main.tex\nINPUT \n", "line 3"),
    ],
)
def test_a_record_that_cannot_be_checked_is_a_violation(tmp_path: Path, text: bytes, why: str) -> None:
    paper, build = _paper(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    data = text.replace(b"{build}", str(build).encode()).replace(b"{other}", str(other).encode())
    found = check_records([_record(tmp_path / "pass-001.fls", data)], build_dir=build, paper_dir=paper, trees=[])
    assert ("invalid", f"pass-001.fls: {why}") in _pairs(found)


def test_an_unreadable_record_is_a_violation(tmp_path: Path) -> None:
    paper, build = _paper(tmp_path)
    found = check_records([tmp_path / "pass-001.fls"], build_dir=build, paper_dir=paper, trees=[])
    assert _pairs(found) == [("invalid", "pass-001.fls: unreadable")]


# =====================================================================================================
# a case-insensitive file system: folders are compared by identity
# =====================================================================================================


def _case_insensitive(folder: Path) -> bool:
    probe = folder / "CaseProbe"
    probe.write_text("x", encoding="utf-8")
    try:
        return (folder / "caseprobe").exists()
    finally:
        probe.unlink()


@pytest.fixture
def icase(tmp_path: Path) -> Path:
    if not _case_insensitive(tmp_path):
        pytest.skip("the temporary folder is on a case-sensitive file system")
    return tmp_path


def _other_case(path: Path) -> Path:
    return Path(str(path).swapcase())


def test_a_build_folder_typed_in_another_case_is_the_build_folder(
    icase: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TeX's PWD has the case on disk; the user typed another one (``-w ~/research`` for ``~/Research``)."""
    monkeypatch.setenv("HOME", str(icase / "nobody"))
    _paper(icase / "Work")
    typed = icase / "work" / "paper"
    record = _record(
        icase / "p.fls",
        f"PWD {(icase / 'Work' / 'paper' / 'build').resolve()}\nINPUT main.tex\nINPUT main.aux\nOUTPUT main.log\nOUTPUT main.pdf\n",
    )
    assert check_records([record], build_dir=typed / "build", paper_dir=typed, trees=[]) == []


def test_trees_in_another_case_are_still_dropped(icase: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = icase / "Home"
    home.mkdir()
    (home / ".zshrc").write_text("k", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    paper, build = _paper(icase / "Work")
    (icase / "Work" / "other.txt").write_text("s", encoding="utf-8")
    record = _record(
        icase / "p.fls",
        f"PWD {build}\nINPUT main.tex\nINPUT {_other_case(home)}/.zshrc\nINPUT {_other_case(icase / 'Work')}/other.txt\n"
        f"INPUT {_other_case(paper)}/paper.toml\n",
    )
    for tree in (_other_case(home), _other_case(icase / "Work")):
        found = check_records([record], build_dir=build, paper_dir=paper, trees=[tree], fonts=[])
        assert [v.kind for v in found] == ["read", "read", "read"], found
        assert found[0].path == "~/.zshrc"  # the home folder is shortened in any spelling


# =====================================================================================================
# XDV: what xdvipdfmx is asked to read
# =====================================================================================================


def _xdv(*specials: bytes, natives: tuple[bytes, ...] = (), fonts: tuple[tuple[bytes, bytes], ...] = ()) -> bytes:
    """A minimal XDV file (id 7): one page with ``specials``, native and TFM font definitions."""
    out = bytearray([247, 7]) + struct.pack(">III", 25400000, 473628672, 1000) + bytes([0])
    defs = bytearray()
    for k, name in enumerate(natives):
        defs += bytes([252]) + struct.pack(">IIH", k, 655360, 0) + bytes([len(name)]) + name + struct.pack(">I", 0)
    for k, (area, name) in enumerate(fonts):
        defs += bytes([243, 100 + k]) + struct.pack(">III", 0, 655360, 655360) + bytes([len(area), len(name)])
        defs += area + name
    bop = len(out)
    out += bytes([139]) + struct.pack(">10i", 1, *[0] * 9) + struct.pack(">i", -1)
    out += defs
    for s in specials:
        out += bytes([242]) + struct.pack(">I", len(s)) + s
    out += bytes([140])
    post = len(out)
    out += bytes([248]) + struct.pack(">IIIIIIHH", bop, 25400000, 473628672, 1000, 0, 0, 1, 1) + defs
    out += bytes([249]) + struct.pack(">I", post) + bytes([7]) + b"\xdf" * 4
    return bytes(out)


ALLOWED_SPECIALS = [
    b"pdf:trailerid [<0123456789abcdef0123456789abcdef> <0123456789abcdef0123456789abcdef>]",
    b"color push rgb 1 0 0", b"color pop", b"background gray 1", b"pdf:pagesize width 597pt height 845pt",
    b"papersize=597.50787pt,845.04684pt", b"landscape", b"dvipdfmx:config C 0x0010", b"dvipdfmx:config z 9",
    b"dvipdfmx:config g 0.0", b"pdf:docinfo<</Title(Image processing)/Creator(LaTeX with hyperref)>>",
    b"pdf:dest (section.1) [@thispage /XYZ @xpos @ypos null]", b"pdf: bcontent", b"pdf:econtent",
    b"pdf:bann<</Type/Annot/Subtype/Link/A<</S/URI/URI(https://x.org)>>>>", b"pdf:eann", b"pdf:code q",
    b"pdf:literal direct 0 g", b"pdf:put @resources << /ColorSpace @cs >>", b"pdf:obj @cs <<>>",
    b"pdf:outline [-] 1<</Title(A)/A<</S/GoTo/D(section.1)>>>>", b"pdf:btrans rotate 30", b"pdf:etrans",
    b"x:gsave", b"x:scale 2 2", b"x:rotate 30", b"x:grestore", b"pdf:bxobj @f width 1pt height 1pt",
    b"pdf:exobj", b"pdf:uxobj @f", b"pdf:stream @s (inline data)", b"  pdf:bcolor [1 0 0]", b"pdf:ecolor",
    b"pdf:image bbox 0 0 1 1 clip 0 width 28.45274pt (figures/acc.png) ",
    b"pdf:image bbox 0 0 1 1 clip 0 width 28.45274pt (figures/acc.png) <</Interpolate true>>",
    b"pdf:image matrix 28.34645 0.0 0.0 28.34645 0.0 0.0 page 0 (./figures/acc.png)",
    b"pdf:image @graphic1 page 2 pagebox cropbox (figures/acc.png)",
]  # fmt: skip
REFUSED_SPECIALS = [
    (b"pdf:fstream @s (/etc/hosts)", "pdf:fstream"), (b"pdf:mapline cmr10 cmr10 </etc/hosts", "pdf:mapline"),
    (b"pdf:mapfile /etc/hosts", "pdf:mapfile"), (b"pdf:tounicode /etc/hosts", "pdf:tounicode"),
    (b"pdf:include (/etc/hosts)", "pdf:include"), (b"pdf:img (figures/acc.png)", "pdf:img"),
    (b"pdf:epdf (figures/acc.png)", "pdf:epdf"), (b"pdf:encrypt ownerpw (x)", "pdf:encrypt"),
    (b"pdf:image (figures/a\\051cc.png)", "pdf:image"), (b"pdf:image <2f6574632f686f737473>", "pdf:image"),
    (b"dvipdfmx:config D cat %i", "dvipdfmx:config"), (b"dvipdfmx:config f /etc/x.map", "dvipdfmx:config"),
    (b"dvipdfmx:config C 0x10 f x.map", "dvipdfmx:config"), (b"x:fontmapline cmr10 /etc/hosts", "x:fontmapline"),
    (b"x:fontmapfile /etc/hosts", "x:fontmapfile"), (b"ps: plotfile /etc/hosts", "ps:"),
    (b"PSfile=/etc/hosts", "PSfile="), (b'html:<img src="/etc/hosts">', "html:"), (b'" newpath', '"'),
    (b"header=/etc/hosts", "header="), (b"postscriptbox{1pt}{1pt}{/etc/hosts}", "postscriptbox"),
    (b"%c\npdf:fstream @s (/etc/hosts)", "?"), (b"\x0cpdf:fstream @s (/etc/hosts)", "?"),
    (b"PDF:fstream @s (/etc/hosts)", "PDF:fstream"), (b"pdf:%\nfstream @s (/etc/hosts)", "pdf:"),
    (b"em:graph /etc/hosts", "em:graph"),
]  # fmt: skip


def _xdv_place(tmp_path: Path) -> tuple[Path, Path, Path]:
    paper, build = _paper(tmp_path)
    (build / "figures").mkdir()
    (build / "figures" / "acc.png").write_bytes(b"png")
    tree = tmp_path / "texlive"
    tree.mkdir()
    (tree / "lm.otf").write_bytes(b"otf")
    (tree / "logo.pdf").write_bytes(b"pdf")
    (tmp_path / "secret.png").write_bytes(b"s")
    return paper, build, tree


def test_xdv_specials_that_read_nothing_pass(tmp_path: Path) -> None:
    paper, build, tree = _xdv_place(tmp_path)
    data = _xdv(*ALLOWED_SPECIALS, f"pdf:image page 1 ({tree}/logo.pdf)".encode(),
                natives=(f"{tree}/lm.otf".encode(),), fonts=((b"", b"cmr10"),))  # fmt: skip
    assert check_xdv(data, build_dir=build, paper_dir=paper, trees=[tree], fonts=[]) == []


@pytest.mark.parametrize(("special", "command"), REFUSED_SPECIALS)
def test_xdv_specials_that_read_files_are_refused(tmp_path: Path, special: bytes, command: str) -> None:
    paper, build, tree = _xdv_place(tmp_path)
    found = check_xdv(_xdv(special), build_dir=build, paper_dir=paper, trees=[tree], fonts=[])
    assert _pairs(found) == [("special", command)]


@pytest.mark.parametrize(
    "name",
    ["../secret.png", "figures/../../secret.png", "{tmp}/secret.png", "$HOME/x.png", "~/x.png", "figures/none.png",
     "figures//acc.png", "{paper}/paper.toml"],
)  # fmt: skip
def test_xdv_pictures_must_lie_in_build_or_a_tree(tmp_path: Path, name: str) -> None:
    paper, build, tree = _xdv_place(tmp_path)
    name = name.replace("{tmp}", str(tmp_path)).replace("{paper}", str(paper))
    found = check_xdv(_xdv(f"pdf:image width 1pt ({name})".encode()), build_dir=build, paper_dir=paper,
                      trees=[tree, tmp_path / "paper"], fonts=[])  # fmt: skip
    assert [v.kind for v in found] == ["read"], found


def test_xdv_fonts_must_lie_in_a_tree_or_a_font_folder(tmp_path: Path) -> None:
    paper, build, tree = _xdv_place(tmp_path)
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / "f.ttc").write_bytes(b"ttc")
    ok = _xdv(natives=(f"{fonts}/f.ttc".encode(), f"{tree}/lm.otf".encode()), fonts=((b"", b"cmr10"),))
    assert check_xdv(ok, build_dir=build, paper_dir=paper, trees=[tree], fonts=[fonts]) == []
    bad = _xdv(natives=(f"{tmp_path}/secret.png".encode(), b"../secret.png"), fonts=((b"/x/", b"cmr10"),))
    found = check_xdv(bad, build_dir=build, paper_dir=paper, trees=[tree], fonts=[fonts])
    assert [v.kind for v in found] == ["read", "read", "read"], found


def test_an_xdv_file_that_cannot_be_checked_is_invalid(tmp_path: Path) -> None:
    paper, build, _tree = _xdv_place(tmp_path)
    good = _xdv(b"pdf:code q")
    assert check_xdv(good, build_dir=build, paper_dir=paper, trees=[], fonts=[]) == []
    pre_end = 15
    bop_p = pre_end + 41  # the bop's pointer to the previous page
    for bad in (
        good[:-5],  # truncated
        good[:1] + b"\x06" + good[2:],  # XDV 6
        good[:bop_p] + struct.pack(">i", 0) + good[bop_p + 4 :],  # a page chain xdvipdfmx reads otherwise
        good + b"\xdf\xdf\xdf\xdfPAGE",  # bytes after the trailer
        good[:pre_end] + bytes([255]) + good[pre_end:],  # an opcode XDV does not have
    ):
        found = check_xdv(bad, build_dir=build, paper_dir=paper, trees=[], fonts=[])
        assert [v.kind for v in found] == ["invalid"], (bad, found)


# =====================================================================================================
# BibTeX and biber: what they would read (the wrapper)
# =====================================================================================================


def test_bibtex_names_are_read_from_every_aux_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main.aux").write_text(
        "\\relax\n\\citation{a}\n\\bibstyle{plainnat}\n\\bibdata{library,/abs/private}\n\\@input{sections/a.aux}\n"
        "  \\BIBDATA{$HOME/x}\r\\bibdata{~/y}\n",
        encoding="utf-8",
    )
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections" / "a.aux").write_text("\\bibstyle{../evil}\n\\@input{../../up.aux}\n", encoding="utf-8")
    names = list(_texpass.aux_names(_texpass._read_small, "main.aux"))
    assert names == [
        ("bibstyle", "plainnat"), ("bibdata", "library"), ("bibdata", "/abs/private"),
        ("@input", "sections/a.aux"), ("bibdata", "$HOME/x"), ("bibdata", "~/y"),
        ("bibstyle", "../evil"), ("@input", "../../up.aux"),
    ]  # fmt: skip
    reads, refused = _texpass.bib_inputs("/nonexistent/bibtex", ["main"])
    assert reads[:2] == ["main.aux", "sections/a.aux"]
    assert refused == [
        ("path", "/abs/private"), ("path", "$HOME/x"), ("path", "~/y"), ("path", "../evil"), ("path", "../../up.aux"),
    ]  # fmt: skip


BCF = """<?xml version="1.0" encoding="UTF-8"?>
<bcf:controlfile version="3.11" bltxversion="3.21" xmlns:bcf="https://sourceforge.net/projects/biblatex">
  <!-- BIBER OPTIONS -->
  <bcf:options component="biber" type="global">
    <bcf:option type="singlevalued"><bcf:key>output_encoding</bcf:key><bcf:value>utf8</bcf:value></bcf:option>
  </bcf:options>
  <bcf:bibdata section="0">
    <bcf:datasource type="file" datatype="bibtex" glob="false">library.bib</bcf:datasource>
  </bcf:bibdata>
</bcf:controlfile>
"""


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (("library.bib<", "https://evil.example/x.bib<"), ("other", "biber: https://evil.example")),
        (('glob="false">library.bib', 'glob="true">*.bib'), ("other", "biber: *.bib")),
        (("library.bib<", "/abs/private.bib<"), ("path", "/abs/private.bib")),
        (('type="file"', 'type="remote"'), ("other", "biber: library.bib")),
        (("<bcf:controlfile", '<!DOCTYPE x [<!ENTITY e SYSTEM "/etc/hosts">]>\n<bcf:controlfile'), ("other", "biber: main.bcf")),
        (("library.bib<", "&e;<"), ("other", "biber: main.bcf")),
        (("</bcf:bibdata>", '<x:datasource xmlns:x="https://sourceforge.net/projects/biblatex">/etc/hosts</x:datasource></bcf:bibdata>'), ("other", "biber: main.bcf")),
        (("output_encoding", "input_directory"), ("other", "biber: input_directory")),
    ],
)  # fmt: skip
def test_biber_data_sources_are_checked(change: tuple[str, str], refusal: tuple[str, str]) -> None:
    assert _texpass.bcf_sources(BCF) == (["library.bib"], [])
    _names, refused = _texpass.bcf_sources(BCF.replace(*change))
    assert refusal in refused, refused


def _fake_program(folder: Path, name: str) -> Path:
    path = folder / name
    path.write_text(f'#!/bin/sh\necho ran > "{folder}/{name}.ran"\necho "fake" > main.fls\n', encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.skipif(sys.platform.startswith("win"), reason="shell scripts as programs")
def test_the_wrapper_refuses_before_bibtex_or_biber_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build, dest, bin_dir = tmp_path / "build", tmp_path / "record", tmp_path / "bin"
    for folder in (build, dest, bin_dir):
        folder.mkdir()
    monkeypatch.chdir(build)
    monkeypatch.setenv(_texpass.RECORD_ENV, str(dest))
    bibtex, biber = _fake_program(bin_dir, "bibtex"), _fake_program(bin_dir, "biber")
    (build / "main.aux").write_text(f"\\bibdata{{{tmp_path}/private}}\n", encoding="utf-8")
    assert _texpass.main([str(bibtex), "main"]) == _texpass.REFUSED_EXIT
    assert not (bin_dir / "bibtex.ran").exists()  # nothing was read
    assert (dest / "bib-001.refused").read_text(encoding="utf-8") == f"path\t{tmp_path}/private\n"
    lines = (dest / "bib-001.fls").read_text(encoding="utf-8").splitlines()
    assert lines[:2] == [f"PWD {os.path.realpath(build)}", "INPUT main.aux"]
    (build / "main.bcf").write_text(BCF, encoding="utf-8")
    (build / "biber.conf").write_text("<config/>", encoding="utf-8")  # biber reads it from the build folder
    assert _texpass.main([str(biber), "main"]) == _texpass.REFUSED_EXIT and not (bin_dir / "biber.ran").exists()
    (build / "biber.conf").unlink()
    assert _texpass.main([str(biber), "main"]) == 0 and (bin_dir / "biber.ran").exists()
    found = recorder_mod.refusals(dest / "bib-001.refused", build_dir=build)
    assert [v.kind for v in found] == ["read"] and found[0].path.endswith("/private")
    assert _pairs(recorder_mod.refusals(dest / "bib-002.refused", build_dir=build)) == [("special", "biber: biber.conf")]


@pytest.mark.skipif(sys.platform.startswith("win"), reason="shell scripts as programs")
def test_the_wrapper_never_keeps_an_old_record_for_a_new_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build, dest = tmp_path / "build", tmp_path / "record"
    build.mkdir()
    dest.mkdir()
    monkeypatch.chdir(build)
    monkeypatch.setenv(_texpass.RECORD_ENV, str(dest))
    tex = _fake_program(tmp_path, "tex")
    silent = tmp_path / "silent"
    silent.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    silent.chmod(0o755)
    assert _texpass.main([str(tex), "main.tex"]) == 0
    assert _texpass.main([str(silent), "main.tex"]) == 0  # wrote no main.fls: the first one must not count
    assert sorted(p.name for p in dest.iterdir()) == ["pass-001.fls", "pass-001.start", "pass-002.start"]


# =====================================================================================================
# the command line: every pass through the wrapper, XeTeX's XDV converted by Orange
# =====================================================================================================


def test_xelatex_builds_stop_at_the_xdv_file() -> None:
    engine = TexEngine(kind="texlive", programs={
        "latexmk": "/t/latexmk", "xelatex": "/t/xelatex", "xdvipdfmx": "/t/xdvipdfmx", "bibtex": "/t/bibtex",
        "biber": "/t/biber",
    })  # fmt: skip
    convert = ["/t/xdvipdfmx", "-q", "-E", "-o", "main.pdf"]  # the XDV file on standard input
    latexmk, tail = build_argv(engine, program="xelatex", bib_backend=None)
    assert "-xdv" in latexmk and "-xelatex" not in latexmk and tail == convert
    recorded, tail = build_argv(engine, program="xelatex", bib_backend="bibtex", record=True)
    wrapper = f"{sys.executable} -I -S {recorder_mod.WRAPPER}"
    assert f"-xelatex={wrapper} /t/xelatex %O %S" in recorded and tail == convert
    perl = [recorded[i + 1] for i, arg in enumerate(recorded) if arg == "-e"]
    assert [bytes.fromhex(code.split("'")[3]).decode() for code in perl] == [f"{wrapper} /t/bibtex", f"{wrapper} /t/biber"]
    plain = TexEngine(kind="texlive", programs={k: v for k, v in engine.programs.items() if k != "latexmk"})
    passes = build_argv(plain, program="xelatex", bib_backend="bibtex", record=True)
    assert [p[4] for p in passes[:-1]] == ["/t/xelatex", "/t/bibtex", "/t/xelatex", "/t/xelatex"]
    assert all(p[:4] == [sys.executable, "-I", "-S", str(recorder_mod.WRAPPER)] for p in passes[:-1])
    assert all("-no-pdf" in p for p in passes if p[4] == "/t/xelatex") and passes[-1] == convert
    pdf = TexEngine(kind="texlive", programs={"latexmk": "/t/latexmk", "pdflatex": "/t/pdflatex"})
    assert len(build_argv(pdf, program="pdflatex", bib_backend=None)) == 1  # pdfTeX writes the PDF itself
    assert not TexEngine(kind="texlive", programs={"xelatex": "/t/xelatex"}).has("xelatex")  # no xdvipdfmx


# =====================================================================================================
# compile_build fails closed
# =====================================================================================================


def _fake_run(monkeypatch: pytest.MonkeyPatch, write: Callable[[Path, Path | None], None], *,
              kind: str = "texlive") -> list[dict[str, Any]]:  # fmt: skip
    """TeX replaced by ``write(build, record_dir)``; returns the keyword arguments of each run."""
    import orange_core.papers.build as build_mod
    import orange_core.papers.service as service_mod

    if kind == "docker":
        engine = TexEngine(kind="docker", docker="/t/docker", image="texlive/texlive:x")
    else:
        engine = TexEngine(kind="texlive", programs={"latexmk": "/t/latexmk", "pdflatex": "/t/pdflatex"})
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)
    calls: list[dict[str, Any]] = []

    def run(tex: TexEngine, build: Path, **kwargs: Any) -> RunOutcome:
        calls.append(kwargs)
        write(build, kwargs.get("record_dir"))
        return RunOutcome(returncode=0)

    monkeypatch.setattr(build_mod, "run_build", run)
    return calls


def _outputs(build: Path) -> None:
    (build / "main.pdf").write_bytes(b"%PDF-1.5\n%%EOF\n")
    (build / "main.log").write_text("Output written on main.pdf (1 page, 10 bytes).\n", encoding="utf-8")


def _pass(record_dir: Path | None, build: Path, n: int, body: str = "", *, fls: bool = True) -> None:
    assert record_dir is not None
    (record_dir / f"pass-{n:03d}.start").write_text("", encoding="utf-8")
    if fls:
        (record_dir / f"pass-{n:03d}.fls").write_text(
            f"PWD {build}\nINPUT main.tex\n{body}OUTPUT main.pdf\n", encoding="utf-8"
        )


def _new_paper(workspace: Workspace) -> tuple[PaperService, Any, Path]:
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    return svc, paper, workspace.root / paper.dir


def test_a_clean_fake_build_passes(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    def write(build: Path, rec: Path | None) -> None:
        _pass(rec, build, 1)
        _pass(rec, build, 2)
        _outputs(build)

    _fake_run(monkeypatch, write)
    svc, paper, _folder = _new_paper(workspace)
    result = svc.build(paper.id)
    assert result.ok, [e.model_dump() for e in result.errors]


@pytest.mark.parametrize(
    ("write", "codes"),
    [
        (lambda b, r: _outputs(b), [("recorder_missing", "main.fls")]),  # a PDF and a log, no record at all
        (lambda b, r: ((b / "main.log").write_text("x", encoding="utf-8"), (b / "main.aux").write_text("", encoding="utf-8")),
         [("recorder_missing", "main.fls")]),  # no PDF, but a log that could quote what was read
        (lambda b, r: (_pass(r, b, 1), _pass(r, b, 2, fls=False), _outputs(b)), [("recorder_missing", "pass-002.fls")]),
        (lambda b, r: (_pass(r, b, 1, "OUTPUT ../escape.txt\n"), _outputs(b)), [("write_outside_build", "escape.txt")]),
        (lambda b, r: (_pass(r, b, 1, "OUTPUT orange-values.tex\n"), _outputs(b)), [("write_outside_build", "orange-values.tex")]),
        (lambda b, r: ((r / "pass-001.start").write_text(""), (r / "pass-001.fls").write_text(""), _outputs(b)),  # type: ignore[operator]
         [("recorder_invalid", "pass-001.fls: empty")]),
        (lambda b, r: ((r / "pass-001.start").write_text(""), (r / "pass-001.fls").write_bytes(  # type: ignore[operator]
            f"PWD {b}\nINPUT main.tex\nINPUT x\0\0\0INPUT /etc/hosts\n".encode()), _outputs(b)),
         [("recorder_invalid", "pass-001.fls: line 3")]),
        (lambda b, r: ((r / "bib-001.refused").write_text("path\t/abs/private\n"), _pass(r, b, 1), _outputs(b)),  # type: ignore[operator]
         [("read_outside_build", "private")]),
    ],
)  # fmt: skip
def test_a_build_that_cannot_be_shown_clean_fails_and_is_deleted(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, write: Any, codes: list[tuple[str, str]]
) -> None:
    _fake_run(monkeypatch, write)
    svc, paper, folder = _new_paper(workspace)
    result = svc.build(paper.id)
    assert not result.ok and result.stage == "compile" and result.pdf is None and result.log is None
    assert [e.code for e in result.errors] == [code for code, _ in codes], result.errors
    assert all(part in (e.detail or "") for e, (_, part) in zip(result.errors, codes, strict=True)), result.errors
    assert not (folder / "build").exists()
    assert svc.build_log(paper.id)["log"] is None


def test_violations_are_capped_and_never_quote_the_log(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    def write(build: Path, rec: Path | None) -> None:
        _pass(rec, build, 1, "".join(f"INPUT /nonexistent/secret-{k}.txt\n" for k in range(25)))
        _outputs(build)
        (build / "main.log").write_text("./main.tex:1: Undefined control sequence SECRET\n", encoding="utf-8")

    _fake_run(monkeypatch, write)
    svc, paper, _folder = _new_paper(workspace)
    result = svc.build(paper.id)
    assert [e.code for e in result.errors] == ["read_outside_build"] * 20
    assert all(e.message is None and e.file is None for e in result.errors)
    assert "SECRET" not in result.model_dump_json()


def test_an_error_inside_the_check_fails_the_build(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A previous build reached stage ``done``; the next one crashes inside the check: its log must not
    be served as the previous build's."""

    def write(build: Path, rec: Path | None) -> None:
        _pass(rec, build, 1)
        _outputs(build)

    _fake_run(monkeypatch, write)
    svc, paper, folder = _new_paper(workspace)
    assert svc.build(paper.id).ok

    def broken(*args: Any, **kwargs: Any) -> list[Violation]:
        raise ValueError("lstat: embedded null character in path")

    monkeypatch.setattr(recorder_mod, "check_records", broken)
    result = svc.build(paper.id)
    assert [(e.code, e.detail) for e in result.errors] == [("recorder_invalid", "check failed (ValueError)")]
    assert not (folder / "build").exists() and svc.build_log(paper.id)["log"] is None
    with pytest.raises(PaperNotFound):
        svc.pdf_path(paper.id)


def test_docker_builds_are_confined_not_recorded(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_run(monkeypatch, lambda build, rec: _outputs(build), kind="docker")
    svc, paper, _folder = _new_paper(workspace)
    result = svc.build(paper.id, engine="docker")
    assert result.ok, [e.model_dump() for e in result.errors]
    assert calls[0]["record_dir"] is None and calls[0]["check_xdv"] is None


def test_the_pdf_is_served_only_with_the_hash_of_its_build(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod
    from orange_core.papers.build import BuildResult

    pdf = b"%PDF-1.5\n% built\n%%EOF\n"
    sha = {"value": hashlib.sha256(pdf).hexdigest()}
    engine = TexEngine(kind="texlive", programs={"latexmk": "/t/latexmk", "pdflatex": "/t/pdflatex"})
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)

    def compile_build(prepared: Any, tex: TexEngine, build: Path, *, timeout_s: float) -> BuildResult:
        (build / "main.pdf").write_bytes(pdf)
        return BuildResult(ok=True, stage="done", paper=prepared.paper_id, engine=tex.as_json(), program="pdflatex",
                           template=prepared.template.id, bibliography=prepared.bib.label,
                           pdf=f"{prepared.rel_dir}/build/main.pdf", pdf_sha256=sha["value"], pages=1,
                           sources_sha256=prepared.sources_sha256)  # fmt: skip

    monkeypatch.setattr(service_mod, "compile_build", compile_build)
    svc, paper, folder = _new_paper(workspace)
    assert svc.build(paper.id).ok and svc.pdf_bytes(paper.id) == pdf
    sha["value"] = ""  # a successful build that recorded no hash (a legacy or hand-made event)
    assert svc.build(paper.id).ok
    for read in (svc.pdf_bytes, svc.pdf_path):
        with pytest.raises(PaperNotFound):
            read(paper.id)
    sha["value"] = hashlib.sha256(pdf).hexdigest()
    assert svc.build(paper.id).ok
    (folder / "build" / "main.pdf").unlink()
    (folder / "build" / "main.pdf").symlink_to(folder / "paper.toml")
    with pytest.raises(PaperNotFound):
        svc.pdf_bytes(paper.id)


# =====================================================================================================
# real builds that try to read outside (the sanitizer switched off)
# =====================================================================================================


def _tex_reads_anywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in ``test_tex_build.py``: every TeX Live reads absolute and ``..`` names (``openin_any=a``)."""
    import orange_core.papers.engine as engine_mod

    real = engine_mod.tex_env
    monkeypatch.setattr(engine_mod, "tex_env", lambda *a, **k: {**real(*a, **k), "openin_any": "a"})


def _without_sanitizer(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.sanitize as sanitize_mod

    monkeypatch.setattr(sanitize_mod, "sanitize_text", lambda *args, **kwargs: [])


def _engine_choice(monkeypatch: pytest.MonkeyPatch, program: str, latexmk: bool) -> None:
    import orange_core.papers.service as service_mod

    engine = discover_engine("texlive", program=program)
    if not latexmk:
        engine = TexEngine(kind="texlive", programs={k: v for k, v in engine.programs.items() if k != "latexmk"})
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)


def _png(path: Path) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00\x80")) + chunk(b"IEND", b""))


def _no_secret_anywhere(root: Path, secret: bytes) -> None:
    leaked = [p for p in root.rglob("*") if p.is_file() and not p.is_symlink() and secret in p.read_bytes()]
    assert not leaked, leaked


@needs_xetex
@pytest.mark.parametrize("latexmk", [True, False])
def test_the_recorder_stops_xelatex_reads_the_sanitizer_missed(
    workspace: Workspace, paper_ws: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, latexmk: bool
) -> None:
    """XeLaTeX (the Chinese template): a figure is fine (xdvipdfmx reads it from build/); a file TeX reads
    is in the recorder file; a file xdvipdfmx would read (``pdf:fstream``) is refused before it runs."""
    _tex_reads_anywhere(monkeypatch)
    _engine_choice(monkeypatch, "xelatex", latexmk)
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-OUTSIDE-PAPER-42\n", encoding="utf-8")
    svc = PaperService(workspace)
    paper = svc.create(title="图迁移", paper_language="zh-CN", authors=["张三"])
    folder = workspace.root / paper.dir
    (folder / "figures").mkdir()
    _png(folder / "figures" / "acc.png")
    write_provenance(folder / "figures" / "acc.png", script="plot.py", ledger_entries=[],
                     runs=[paper_ws["for_paper"]], inputs=svc.figure_inputs())  # fmt: skip
    intro = folder / "sections" / "introduction.tex"
    intro.write_text("\\section{引言}\n图\\includegraphics[width=1cm]{figures/acc.png}。\n", encoding="utf-8")
    clean = svc.build(paper.id, timeout_s=300)
    assert clean.ok and clean.program == "xelatex", [e.model_dump() for e in clean.errors]
    _without_sanitizer(monkeypatch)
    for body, code in (
        (f"\\special{{pdf:fstream @s ({secret})}}\\special{{pdf:put @catalog << /OrangeLeak @s >>}}", "special_refused"),
        (f"\\begin{{input}}{{{secret}}}\\end{{input}}", "read_outside_build"),
    ):
        intro.write_text(f"\\section{{引言}}\n{body}\n", encoding="utf-8")
        result = svc.build(paper.id, timeout_s=300)
        assert not result.ok and result.stage == "compile" and result.pdf is None
        assert [e.code for e in result.errors] == [code], [e.model_dump() for e in result.errors]
        assert not (folder / "build").exists()
        _no_secret_anywhere(workspace.root, b"SECRET-OUTSIDE")
    assert result.errors[0].detail and result.errors[0].detail.endswith("secret.txt")


@needs_tex
@pytest.mark.parametrize("latexmk", [True, False])
def test_the_recorder_stops_bibtex_reads_the_sanitizer_missed(
    workspace: Workspace, paper_ws: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, latexmk: bool
) -> None:
    """BibTeX has no recorder file: a ``\\bibdata`` that names a file outside is refused before BibTeX
    runs (latexmk's ``$bibtex`` and Orange's own passes), so nothing of it reaches ``main.bbl``."""
    _tex_reads_anywhere(monkeypatch)
    _engine_choice(monkeypatch, "pdflatex", latexmk)
    (tmp_path / "private.bib").write_text("@misc{leak, title={TOPSECRETBIB}}\n", encoding="utf-8")
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    intro = folder / "sections" / "introduction.tex"
    intro.write_text(f"\\section{{Intro}}\nAs [@{paper_ws['good']}] said.\n", encoding="utf-8")
    assert svc.build(paper.id).ok
    _without_sanitizer(monkeypatch)
    intro.write_text(  # TeX writes "\b ibdata" as \bibdata; the citation gate knows no such command
        f"\\section{{Intro}}\nAs [@{paper_ws['good']}] said.\n"
        f"\\makeatletter\\immediate\\write\\@auxout{{\\string\\b ibdata{{{tmp_path}/private}}}}\\makeatother\n",
        encoding="utf-8",
    )
    result = svc.build(paper.id)
    assert not result.ok and [e.code for e in result.errors] == ["read_outside_build"], result.errors
    assert (result.errors[0].detail or "").endswith("/private") and not (folder / "build").exists()
    _no_secret_anywhere(workspace.root, b"TOPSECRETBIB")


@needs_tex
def test_a_bibtex_pass_runs_through_the_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """At the engine: BibTeX is not run for a refused ``\\bibdata`` (no ``main.bbl`` with the entries),
    and a clean bibliography leaves a record of the files BibTeX read."""
    _tex_reads_anywhere(monkeypatch)
    (tmp_path / "private.bib").write_text("@misc{leak, title={TOPSECRETBIB}}\n", encoding="utf-8")
    engine = discover_engine("texlive", program="pdflatex")
    for latexmk in (True, False):
        tex = engine if latexmk else TexEngine(kind="texlive", programs={k: v for k, v in engine.programs.items() if k != "latexmk"})
        build, record = tmp_path / f"build-{latexmk}", tmp_path / f"record-{latexmk}"
        build.mkdir()
        record.mkdir()
        (build / "library.bib").write_text("@misc{a, title={Alpha}}\n", encoding="utf-8")
        (build / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}\\cite{a}\\nocite{*}\\bibliographystyle{plain}"
            f"\\bibliography{{library,{tmp_path}/private}}\\end{{document}}\n",
            encoding="utf-8",
        )
        run_build(tex, build, program="pdflatex", bib_backend="bibtex", timeout_s=120, record_dir=record)
        assert sorted(p.name for p in record.glob("bib-*.refused")), latexmk
        assert b"TOPSECRETBIB" not in ((build / "main.bbl").read_bytes() if (build / "main.bbl").exists() else b"")
        (build / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}\\cite{a}\\bibliographystyle{plain}"
            "\\bibliography{library}\\end{document}\n",
            encoding="utf-8",
        )
        for p in [*record.iterdir(), *build.glob("main.*")]:
            if p.name != "main.tex":
                p.unlink()
        outcome = run_build(tex, build, program="pdflatex", bib_backend="bibtex", timeout_s=120, record_dir=record)
        assert outcome.returncode == 0 and not list(record.glob("bib-*.refused"))
        bib = sorted(record.glob("bib-*.fls"))
        assert bib and "INPUT ./library.bib" in bib[0].read_text(encoding="utf-8")
        found = check_records(sorted(record.glob("pass-*.fls")), build_dir=build, paper_dir=tmp_path / "paper",
                              trees=tex_trees(tex), program_records=bib)  # fmt: skip
        assert found == []


@needs_tex
def test_a_write_outside_the_rules_fails_a_real_build(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``openout_any=p`` lets TeX write ``build/orange-values.tex``; the recorder check refuses it."""
    _without_sanitizer(monkeypatch)
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    (folder / "sections" / "introduction.tex").write_text(
        "\\section{Intro}\n\\newwrite\\f\\immediate\\openout\\f=orange-values.tex\\immediate\\write\\f{x}"
        "\\immediate\\closeout\\f\n",
        encoding="utf-8",
    )
    result = svc.build(paper.id)
    assert [e.code for e in result.errors] == ["write_outside_build"], result.errors
    assert (result.errors[0].detail or "").endswith("build/orange-values.tex") and not (folder / "build").exists()


@needs_xetex
def test_a_real_xdv_file_passes_the_check(tmp_path: Path) -> None:
    """What XeTeX and its drivers write for figures, colours, links, outlines, rotations and TikZ-like
    graphics reads nothing outside: the allowlist does not refuse ordinary documents."""
    build = tmp_path / "build"
    (build / "figures").mkdir(parents=True)
    _png(build / "figures" / "acc.png")
    (build / "main.tex").write_text(
        "\\documentclass{article}\\usepackage{graphicx,xcolor}\\usepackage[hidelinks]{hyperref}\n"
        "\\begin{document}\\tableofcontents\\section{A}\\label{a} \\textcolor{red}{red} \\href{https://x.org}{x}\n"
        "\\includegraphics[width=1cm]{figures/acc.png} \\rotatebox{30}{r} \\scalebox{2}{s} \\colorbox{yellow}{b}\n"
        "\\XeTeXpicfile \"figures/acc.png\" width 1cm \\end{document}\n",
        encoding="utf-8",
    )
    engine = discover_engine("texlive", program="xelatex")
    seen: list[list[Violation]] = []

    def check(data: bytes) -> list[Violation]:
        seen.append(check_xdv(data, build_dir=build, paper_dir=tmp_path / "paper", trees=tex_trees(engine)))
        return seen[-1]

    outcome = run_build(engine, build, program="xelatex", bib_backend=None, timeout_s=300,
                        record_dir=tmp_path, check_xdv=check)  # fmt: skip
    assert outcome.returncode == 0 and seen == [[]] and (build / "main.pdf").is_file(), outcome.stderr_tail
