"""Unpacking an arXiv e-print (untrusted archive): only regular TeX files with safe names, size caps,
archive bombs stopped, PDF-only submissions recognised."""

from __future__ import annotations

import gzip
import io
import tarfile
import tempfile
from pathlib import Path

import pytest
from orange_core.references import arxiv_source
from orange_core.references.arxiv_source import safe_member_name, unpack_eprint
from orange_core.references.errors import FulltextTooLarge, FulltextUnreadable

from .conftest import MAIN_TEX, build_pdf, eprint_tar


def _tar(members: list[tuple[tarfile.TarInfo, bytes | None]], *, compress: bool = True) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return gzip.compress(raw.getvalue()) if compress else raw.getvalue()


def _file(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def _special(name: str, kind: bytes, link: str = "") -> tuple[tarfile.TarInfo, None]:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info, None


def _unpack(tmp_path: Path, payload: bytes) -> tuple[arxiv_source.Eprint, Path]:
    """Unpack ``payload`` into a fresh folder below ``tmp_path``."""
    work = Path(tempfile.mkdtemp(dir=tmp_path))
    archive = work / "eprint"
    archive.write_bytes(payload)
    dest = work / "out"
    return unpack_eprint(archive, dest), dest


def _written(dest: Path) -> list[str]:
    return sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file() or p.is_symlink())


def test_a_normal_source_tarball(tmp_path: Path) -> None:
    eprint, dest = _unpack(
        tmp_path,
        eprint_tar(
            {
                "main.tex": MAIN_TEX,
                "sections/method.tex": "\\section{Method}",
                "refs.bib": "@article{x,}",
                "main.bbl": "\\begin{thebibliography}{1}\\end{thebibliography}",
                "figures/plot.png": b"\x89PNG....",
                "run.sh": "rm -rf ~",
            }
        ),
    )
    assert eprint.kind == "tar"
    assert sorted(eprint.files) == ["main.bbl", "main.tex", "refs.bib", "sections/method.tex"]
    assert _written(dest) == ["main.bbl", "main.tex", "refs.bib", "sections/method.tex"]
    assert eprint.skipped == {"not_source": 2}
    assert (dest / "main.tex").read_text(encoding="utf-8") == MAIN_TEX


def test_dangerous_members_are_never_written(tmp_path: Path) -> None:
    payload = _tar(
        [
            _file("../escape.tex", b"\\documentclass{article}"),
            _file("/abs/root.tex", b"x"),
            _file("dir/../../up.tex", b"x"),
            _file("back\\slash.tex", b"x"),
            _file("c:/drive.tex", b"x"),
            _special("link.tex", tarfile.SYMTYPE, "/etc/passwd"),
            _special("hard.tex", tarfile.LNKTYPE, "main.tex"),
            _special("dev.tex", tarfile.CHRTYPE),
            _special("fifo.tex", tarfile.FIFOTYPE),
            _special("folder", tarfile.DIRTYPE),
            _file("main.tex", b"\\documentclass{article}"),
            _file("main.tex", b"a second copy must not overwrite the first"),
        ]
    )
    eprint, dest = _unpack(tmp_path, payload)
    assert eprint.files == ["main.tex"]
    assert _written(dest) == ["main.tex"]
    assert (dest / "main.tex").read_bytes() == b"\\documentclass{article}"
    assert eprint.skipped == {"unsafe_name": 5, "not_regular": 5, "duplicate": 1}
    assert not list(tmp_path.rglob("escape.tex")) and not list(tmp_path.rglob("up.tex"))


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("a/b.tex", "a/b.tex"),
        ("./a//b.tex", "a/b.tex"),
        ("../a.tex", None),
        ("a/../../b.tex", None),
        ("/a.tex", None),
        ("a\\b.tex", None),
        ("a\x00.tex", None),
        ("", None),
        ("C:/a.tex", None),
    ],
)
def test_safe_member_name(name: str, safe: str | None) -> None:
    assert safe_member_name(name) == safe


def test_size_and_count_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arxiv_source, "MAX_MEMBER_BYTES", 100)
    monkeypatch.setattr(arxiv_source, "MAX_MEMBERS", 3)
    payload = _tar(
        [
            _file("big.tex", b"x" * 101),
            _file("a.tex", b"a"),
            _file("b.tex", b"b"),
            _file("c.tex", b"c"),
            _file("d.tex", b"d"),
        ]
    )
    eprint, dest = _unpack(tmp_path, payload)
    assert eprint.files == ["a.tex", "b.tex"]
    assert eprint.skipped == {"too_large": 1, "too_many": 1}
    assert _written(dest) == ["a.tex", "b.tex"]


def test_an_archive_bomb_stops_at_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arxiv_source, "MAX_UNPACKED_BYTES", 64 * 1024)
    bomb = _tar([_file("main.tex", b"\\" + b"0" * (2 * 1024 * 1024))])
    assert len(bomb) < 64 * 1024  # small on the wire, large once unpacked
    with pytest.raises(FulltextTooLarge) as err:
        _unpack(tmp_path, bomb)
    assert err.value.details["reason"] == "unpacked"
    single = gzip.compress(b"\\documentclass{article}" + b" " * (2 * 1024 * 1024))
    with pytest.raises(FulltextTooLarge):
        _unpack(tmp_path, single)


def test_a_gzipped_single_file_is_the_main_tex(tmp_path: Path) -> None:
    eprint, dest = _unpack(tmp_path, gzip.compress(MAIN_TEX.encode("utf-8")))
    assert eprint.kind == "tex" and eprint.files == ["main.tex"]
    assert (dest / "main.tex").read_text(encoding="utf-8") == MAIN_TEX
    # an uncompressed TeX file too
    plain, _ = _unpack(tmp_path, MAIN_TEX.encode())
    assert plain.kind == "tex"


def test_pdf_only_submissions_and_garbage(tmp_path: Path) -> None:
    pdf, dest = _unpack(tmp_path, build_pdf(["Only a PDF"]))
    assert pdf.kind == "pdf" and _written(dest) == []
    assert pdf.pdf is not None and pdf.pdf.read_bytes() == build_pdf(["Only a PDF"])
    gz_pdf, gz_dest = _unpack(tmp_path, gzip.compress(build_pdf(["x"])))
    assert gz_pdf.kind == "pdf" and gz_pdf.pdf == gz_dest / "eprint.pdf"
    assert gz_pdf.pdf.read_bytes() == build_pdf(["x"])
    unknown, _ = _unpack(tmp_path, b"\x00\x01binary junk")
    assert unknown.kind == "unknown"
    with pytest.raises(FulltextUnreadable) as err:
        _unpack(tmp_path, b"\x1f\x8b" + b"not gzip at all" * 10)
    assert err.value.details["reason"] == "archive"
