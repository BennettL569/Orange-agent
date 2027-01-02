"""Safe TeX build: engine discovery (D10 order), the command line and environment, log parsing, and
real compiles of test documents (skipped where TeX Live is not installed, e.g. on CI)."""

from __future__ import annotations

import json
import os
import struct
import time
import zlib
from datetime import UTC
from pathlib import Path
from typing import Any

import pytest
from orange_core.errors import ReadOnlyWorkspace
from orange_core.literature import Library
from orange_core.papers import PaperNotFound, PaperService, TexEngineNotFound
from orange_core.papers.engine import (
    DEFAULT_DOCKER_IMAGE,
    TexEngine,
    build_argv,
    discover_engine,
    run_build,
    tex_env,
)
from orange_core.papers.errors import FigureInputsInvalid
from orange_core.papers.figures import FigureInputs, check_figure, write_provenance
from orange_core.papers.recorder import check_records, tex_trees
from orange_core.papers.texlog import parse_blg, parse_log, read_log
from orange_core.workspace import Workspace

from .conftest import record, work

# Real compiles: skipped without TeX Live, a failure in the CI job ``tex`` (ORANGE_REQUIRE_TEX=1,
# orange_core.testing_tex).
needs_tex = pytest.mark.needs_tex
needs_xetex = pytest.mark.needs_tex("xelatex")


def _missing_cjk_files() -> list[str]:
    """The CJK files missing from the TeX installation, including the traditional font."""
    from orange_core.papers.cjk import CJK_FALLBACK_FILES, CJK_FILES

    engine = discover_engine("texlive", program="pdflatex")
    return [f for f in (*CJK_FILES, *CJK_FALLBACK_FILES) if not engine.has_tex_file(f)]


# ============================================================================================
# discovery, argv, environment (no TeX needed)
# ============================================================================================


def _fake_bin(tmp_path: Path, *names: str) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    for name in names:
        path = folder / name
        path.write_text("#!/bin/sh\necho 'fake 1.0'\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
    return folder


def test_discovery_order_and_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.engine as engine_mod

    monkeypatch.setattr(engine_mod, "_EXTRA_BIN_DIRS", ())
    folder = _fake_bin(tmp_path, "latexmk", "pdflatex", "bibtex", "kpsewhich", "tectonic")
    which = lambda name: str(folder / name) if (folder / name).exists() else None  # noqa: E731
    found = discover_engine("auto", program="pdflatex", which=which)
    assert found.kind == "texlive" and found.programs["latexmk"].endswith("latexmk")
    # xelatex is missing from this TeX: no Docker → Tectonic
    assert discover_engine("auto", program="xelatex", which=which).kind == "tectonic"
    # Tectonic has no biber
    with pytest.raises(TexEngineNotFound) as info:
        discover_engine("auto", program="xelatex", bib_backend="biber", which=which)
    assert info.value.details["tried"] == "texlive, docker, tectonic"
    with pytest.raises(TexEngineNotFound):
        discover_engine("auto", which=lambda name: None)
    with pytest.raises(TexEngineNotFound):
        discover_engine("miktex", which=which)


def test_docker_is_used_only_with_the_image_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.engine as engine_mod

    monkeypatch.setattr(engine_mod, "_EXTRA_BIN_DIRS", ())
    folder = tmp_path / "bin"
    folder.mkdir()
    calls = tmp_path / "calls.txt"
    docker = folder / "docker"
    docker.write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\ncase "$1" in version) echo 27.0;; image) '
        f'[ -f {tmp_path}/have-image ] && echo "texlive/texlive@sha256:abc" && exit 0; exit 1;; esac\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    which = lambda name: str(folder / name) if (folder / name).exists() else None  # noqa: E731
    with pytest.raises(TexEngineNotFound):
        discover_engine("docker", which=which)
    (tmp_path / "have-image").write_text("", encoding="utf-8")
    engine = discover_engine("auto", which=which)
    assert (
        engine.kind == "docker"
        and engine.image == DEFAULT_DOCKER_IMAGE
        and engine.image_digest.endswith("abc")
    )
    assert "pull" not in calls.read_text(encoding="utf-8")  # never pulled
    argv = build_argv(engine, program="xelatex", bib_backend="biber", workdir=tmp_path, container="c1")[0]
    for flag in (
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "no-new-privileges",
        "--pids-limit",
    ):
        assert flag in argv
    assert "shell_escape=f" in argv and "openout_any=p" in argv and f"{tmp_path}:/work" in argv
    assert "MKTEXTFM=0" in argv
    assert argv[argv.index(engine.image) + 1 :][:3] == ["latexmk", "-norc", "-xelatex"]


def test_latexmk_and_fallback_argv() -> None:
    texlive = TexEngine(
        kind="texlive", programs={"latexmk": "/t/latexmk", "pdflatex": "/t/pdflatex", "bibtex": "/t/bibtex"}
    )
    (cmd,) = build_argv(texlive, program="pdflatex", bib_backend="bibtex")
    assert cmd == [
        "/t/latexmk", "-norc", "-pdf", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error",
        "-no-shell-escape", "-recorder", "-bibtex", "main.tex",
    ]  # fmt: skip
    plain = TexEngine(kind="texlive", programs={"pdflatex": "/t/pdflatex", "bibtex": "/t/bibtex"})
    passes = build_argv(plain, program="pdflatex", bib_backend="bibtex")
    assert [p[0] for p in passes] == ["/t/pdflatex", "/t/bibtex", "/t/pdflatex", "/t/pdflatex"]
    assert all("-no-shell-escape" in p for p in passes if p[0].endswith("pdflatex"))
    tectonic = TexEngine(kind="tectonic", tectonic="/t/tectonic")
    assert build_argv(tectonic, program="pdflatex", bib_backend="bibtex")[0][:5] == [
        "/t/tectonic", "-X", "compile", "--untrusted", "--only-cached",
    ]  # fmt: skip


def test_environment_is_clean_and_paranoid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORANGE_SECRET_OPENAI", "sk-test-secret")
    monkeypatch.setenv("TEXINPUTS", "/home/me//")
    monkeypatch.setenv("TEXMFOUTPUT", "/")
    env = tex_env(TexEngine(kind="texlive", programs={"pdflatex": "/opt/tex/bin/pdflatex"}), None)
    assert env["openin_any"] == "p" and env["openout_any"] == "p" and env["shell_escape"] == "f"
    assert env["MKTEXTFM"] == "0"  # no mktextfm: it writes into the user's TeX tree
    assert env["PATH"].split(os.pathsep)[0] == "/opt/tex/bin"
    assert "ORANGE_SECRET_OPENAI" not in env and "TEXINPUTS" not in env and "TEXMFOUTPUT" not in env


# ============================================================================================
# logs
# ============================================================================================

LOG = r"""This is pdfTeX, Version 3.141592653-2.6-1.40.27 (TeX Live 2026) (preloaded format=pdflatex)
(./main.tex
LaTeX2e <2025-11-01>
(/usr/local/texlive/2026/texmf-dist/tex/latex/base/article.cls
Document Class: article 2025/01/22 v1.4n Standard LaTeX document class
) (./orange-values.tex) (./sections/intro.tex
LaTeX Warning: Reference `fig:missing' on page 1 undefined on input line 7.

LaTeX Warning: Citation `nobody2020' on page 1 undefined on input line 9.

Overfull \hbox (12.3456pt too wide) in paragraph at lines 11--13
[]\T1/lmr/m/n/10 averyveryverylongword
./sections/intro.tex:15: Undefined control sequence.
l.15 \foo
         {}
./sections/intro.tex:17: Package orange-values Error: Unknown value key `R0001.f1'.
)
! Emergency stop.
<*> main.tex
LaTeX Warning: Label `sec:x' multiply defined.
LaTeX Warning: There were undefined references.
Output written on main.pdf (3 pages, 12345 bytes).
"""


def test_parse_log() -> None:
    report = parse_log(
        LOG,
        file_map={
            "sections/intro.tex": "papers/W0001/sections/intro.tex",
            "main.tex": "papers/W0001/main.tex",
        },
    )
    assert [(e.kind, e.file, e.line, e.key) for e in report.errors] == [
        ("error", "papers/W0001/sections/intro.tex", 15, None),
        ("unknown_value_key", "papers/W0001/sections/intro.tex", 17, "R0001.f1"),
        ("error", "papers/W0001/main.tex", None, None),
    ]
    assert report.errors[0].message == "Undefined control sequence."
    kinds = [(w.kind, w.file, w.line, w.key) for w in report.warnings]
    assert ("undefined_reference", "papers/W0001/sections/intro.tex", 7, "fig:missing") in kinds
    assert ("undefined_citation", "papers/W0001/sections/intro.tex", 9, "nobody2020") in kinds
    assert ("overfull_box", "papers/W0001/sections/intro.tex", 11, None) in kinds
    assert ("duplicate_label", None, None, "sec:x") in kinds
    assert ("undefined_references_summary", None, None, None) in kinds
    assert report.pages == 3


def test_parse_blg() -> None:
    biber = "[0] Config.pm:307> INFO - This is Biber 2.20\n[52] Biber.pm:1> ERROR - BibTeX subsystem: x.bib, line 3, syntax error\n[53] WARN - Duplicate entry key 'a'\n"
    report = parse_blg(biber)
    assert [e.kind for e in report.errors] == ["bibliography_error"] and [
        w.kind for w in report.warnings
    ] == ["bibliography_warning"]
    bibtex = "Warning--I didn't find a database entry for \"smith2020\"\nI couldn't open database file library.bib\n"
    report = parse_blg(bibtex)
    assert report.warnings[0].key == "smith2020" and report.errors[0].kind == "bibliography_error"


def test_parse_log_missing_characters() -> None:
    """A character no font can print is ``missing_character``: LaTeX's Unicode error, the CJK fonts'
    no-glyph and font-plane errors, and every ``Missing character:`` line. ``nullfont`` and invisible
    characters are ignored, a character is reported once whatever font names it, and the fatal line is
    dropped after another error but kept when it is the only one."""
    log = (
        "./main.tex:34: LaTeX Error: Unicode character 图 (U+56FE)\n"
        "./s.tex:1: Package orange-cjk Error: No glyph for character 55/134.\n"
        "./s.tex:1: Font C70/gbsn/m/n/10.95/1e=gbsnu1e at 10.95pt not loadable: Metric (TFM) file not found.\n"
        "./s.tex:1:  ==> Fatal error occurred, no output PDF file produced!\n"
        "Missing character: There is no 𒀀 (U+12000) in font [lmroman12-regular]:mapping=tex-text;!\n"
        "Missing character: There is no 한 (U+D55C) in font STSong/OT:script=hani;language=dflt;!\n"
        "Missing character: There is no 한 (U+D55C) in font AnotherFont!\n"  # same character, second font: once
        "Missing character: There is no a in font nullfont!\n"  # nullfont: ignored
        "Missing character: There is no ​ (U+200B) in font [lmroman12-regular]:mapping=tex-text;!\n"  # invisible
    )
    report = parse_log(
        log, file_map={"main.tex": "papers/W0001/main.tex", "s.tex": "papers/W0001/sections/s.tex"}
    )
    assert [(e.kind, e.char, e.plane, e.key) for e in report.errors] == [
        ("missing_character", "图", None, "图 (U+56FE)"),
        ("missing_character", "喆", None, "喆 (U+5586)"),  # 55/134 = 0x5586
        ("missing_character", None, 0x1E, "U+1E00–U+1EFF"),  # plane 1e holds ạ U+1EA1
        ("missing_character", "𒀀", None, "𒀀 (U+12000)"),
        ("missing_character", "한", None, "한 (U+D55C)"),
    ]
    assert [(e.file, e.line) for e in report.errors] == [
        ("papers/W0001/main.tex", 34),
        ("papers/W0001/sections/s.tex", 1),
        ("papers/W0001/sections/s.tex", 1),
        (None, None),  # a Missing character line has no location of its own
        (None, None),
    ]
    assert not any("Fatal error" in e.message for e in report.errors)  # dropped after an error
    alone = parse_log("./s.tex:1:  ==> Fatal error occurred, no output PDF file produced!\n")
    assert [e.kind for e in alone.errors] == ["error"]  # kept when it is the only error
    assert alone.errors[0].message.startswith("==> Fatal error occurred")
    dotted = parse_log(
        "./s.tex:3: Missing character: There is no 𒀀 (U+12000) in font [lmroman12-regular]:mapping=tex-text;.\n"
        "Missing character: There is no a in font nullfont.\n"
    )
    assert [(e.kind, e.char) for e in dotted.errors] == [("missing_character", "𒀀")]
    invalid = parse_log(
        "Missing character: There is no X (U+110000) in font abc!\n"
        "Missing character: There is no Y (U+D800) in font abc.\n"
        "Missing character: There is no X (U+D800) in font def!\n"
        "! LaTeX Error: Unicode character X (U+D800)\n"
        "./s.tex:1: Package orange-cjk Error: No glyph for character 1100/0.\n"
    )
    assert [(e.kind, e.char, e.key) for e in invalid.errors] == [
        ("missing_character", None, "U+110000"),
        ("missing_character", None, "U+D800"),
        ("missing_character", None, "U+D800"),
        ("missing_character", None, "U+110000"),
    ]


@pytest.mark.parametrize("what", ["Font ecrm1000 at 600 not found", "cannot open encoding file for reading"])
def test_a_fatal_error_of_pdftex_is_named(what: str) -> None:
    """A font that is not installed: without this line only undefined references were left to read."""
    report = parse_log(
        "LaTeX Warning: Reference `a' on page 1 undefined on input line 5.\n"
        f"!pdfTeX error: pdflatex (file ecrm1000): {what}\n"
        " ==> Fatal error occurred, no output PDF file produced!\n"
    )
    assert [e.message for e in report.errors] == [f"pdfTeX error: pdflatex (file ecrm1000): {what}"]


def test_truncated_log_keeps_missing_characters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.papers import texlog

    monkeypatch.setattr(texlog, "MAX_LOG_BYTES", 64)
    path = tmp_path / "main.log"
    path.write_text("Missing character: There is no 𒀀 (U+12000) in font abc!\n" + "filler\n" * 20,
                    encoding="utf-8")
    text, truncated = read_log(path)
    assert truncated and text.endswith("filler\n" * 9)
    assert [(e.kind, e.char) for e in parse_log(text).errors] == [("missing_character", "𒀀")]


def test_missing_character_ignores_non_diagnostic_lines_and_keeps_location() -> None:
    log = (
        "Overfull \\hbox (12.0pt too wide) in paragraph at lines 2--3\n"
        "\\T1/lmtt/m/n/10.95 Missing character: There is no X (U+0058) in font VeryLongFont0123456789!\n"
        "Underfull \\hbox (badness 10000) in paragraph at lines 4--5\n"
        "\\OT1/cmr/m/n/10 Missing character: There is no Y (U+0059) in font cmr10!\n"
        "l.5 \\texttt{Missing character: There is no Z (U+005A) in font foo!}\n"
        "  Missing character: There is no W (U+0057) in font foo!\n"
        "Note: Missing character: There is no Q (U+0051) in font foo!\n"
    )
    assert parse_log(log).errors == []

    located = (
        "(./sections/introduction.tex\n"
        "./sections/introduction.tex:4: Missing character: There is no 𒀀 (U+12000) in font [lmroman10-regular]:mapping=tex-text;.\n"
        "! Missing character: There is no 한 (U+D55C) in font STSong.\n"
        "l.7 Real error here: 한\n"
        "Missing character: There is no ạ (U+1EA1) in font cmr10!\n"
        ")\n"
    )
    report = parse_log(located, file_map={"sections/introduction.tex": "papers/W0001/sections/introduction.tex"})
    assert [(e.kind, e.char, e.file, e.line) for e in report.errors] == [
        ("missing_character", "𒀀", "papers/W0001/sections/introduction.tex", 4),
        ("missing_character", "한", "papers/W0001/sections/introduction.tex", 7),
        ("missing_character", "ạ", None, None),
    ]


def test_read_log_skips_noise_bounds_memory_and_reports_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.papers import texlog

    monkeypatch.setattr(texlog, "MAX_LOG_BYTES", 128)
    # 1. nullfont, invisible, prose, and duplicate lines do not exhaust the head cap
    p1 = tmp_path / "noise.log"
    p1.write_text(
        "Missing character: There is no a in font nullfont!\n" * 1000
        + "Missing character: There is no \u200b (U+200B) in font cmr10!\n" * 200
        + "\\T1/lmtt/m/n/10.95 Missing character: There is no X (U+0058) in font tt!\n" * 200
        + "Missing character: There is no 𒀀 (U+12000) in font lmroman12-regular!\n" * 200
        + "filler\n" * 40,
        encoding="utf-8",
    )
    t1, trunc1 = read_log(p1)
    assert trunc1
    assert [(e.kind, e.char) for e in parse_log(t1, truncated=True).errors] == [("missing_character", "𒀀")]

    # 2. long diagnostic-prefixed lines stay bounded in bytes AND produce an error (never silent)
    p2 = tmp_path / "long_lines.log"
    p2.write_text(
        ("Missing character: There is no a in font nullfont! " + "x" * 10_000 + "\n") * 200
        + "tail\n" * 50,
        encoding="utf-8",
    )
    t2, trunc2 = read_log(p2)
    assert trunc2 and len(t2.encode("utf-8")) < 1024
    r2 = parse_log(t2, truncated=True)
    assert any(e.kind == "missing_characters_truncated" for e in r2.errors), r2.errors

    # 3. single huge line without newline: non-diagnostic stays clean, diagnostic fails closed
    p3 = tmp_path / "single_clean.log"
    p3.write_text("a" * 200_000, encoding="utf-8")
    t3, trunc3 = read_log(p3)
    assert trunc3 and len(t3.encode("utf-8")) == 128 and parse_log(t3, truncated=True).errors == []

    p4 = tmp_path / "single_diag.log"
    p4.write_text("Missing character: There is no X (U+0058) in font " + "a" * 200_000, encoding="utf-8")
    t4, trunc4 = read_log(p4)
    assert trunc4 and len(t4.encode("utf-8")) < 1024
    assert any(e.kind == "missing_characters_truncated" for e in parse_log(t4, truncated=True).errors)

    # 4. hitting the real line cap reports overflow too
    monkeypatch.setattr(texlog, "MAX_LOG_BYTES", 4096)
    monkeypatch.setattr(texlog, "MAX_HEAD_MISSING_LINES", 3)
    p5 = tmp_path / "cap.log"
    lines = [f"Missing character: There is no {chr(0x4E00 + i)} (U+{0x4E00 + i:04X}) in font f!\n" for i in range(5)]
    p5.write_text("".join(lines) + "filler\n" * 700, encoding="utf-8")
    t5, trunc5 = read_log(p5)
    assert trunc5
    r5 = parse_log(t5, truncated=True)
    assert any(e.kind == "missing_characters_truncated" for e in r5.errors), r5.errors
    assert len([e for e in r5.errors if e.kind == "missing_character"]) == 3


def test_compile_build_deletes_pdf_on_truncated_missing_characters(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.papers import build as build_mod
    from orange_core.papers import service as service_mod
    from orange_core.papers import texlog
    from orange_core.papers.engine import RunOutcome, TexEngine

    monkeypatch.setattr(texlog, "MAX_LOG_BYTES", 128)
    engine = TexEngine(kind="docker", docker="/t/docker", image="texlive/texlive:x")
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)

    def fake_run(tex: TexEngine, build_dir: Path, **kwargs: Any) -> RunOutcome:
        (build_dir / "main.pdf").write_bytes(b"%PDF-1.4\n")
        (build_dir / "main.log").write_text(
            ("Missing character: There is no a in font nullfont! " + "x" * 10_000 + "\n") * 5
            + "Output written on main.pdf (1 page, 100 bytes).\n"
            + "tail\n" * 40,
            encoding="utf-8",
        )
        return RunOutcome(returncode=0, duration_s=0.1)

    monkeypatch.setattr(build_mod, "run_build", fake_run)
    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(folder, "sections/introduction.tex", "\\section{Intro}\nPlain English.\n")
    result = svc.build(paper.id, timeout_s=30)
    assert not result.ok and result.stage == "compile" and result.pdf is None
    assert not (folder / "build/main.pdf").exists()
    assert any(e.code == "missing_characters_truncated" for e in result.errors)


# ============================================================================================
# real compiles
# ============================================================================================


def _png(path: Path) -> None:
    """A valid 1x1 grey PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    raw = b"\x00\x80"
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    path.write_bytes(data)


@needs_tex
def test_engine_blocks_shell_escape_and_writes_outside(tmp_path: Path) -> None:
    """Defense in depth below the sanitizer: even TeX that tries runs without shell and writes nothing outside."""
    build = tmp_path / "build"
    build.mkdir()
    (build / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\immediate\\write18{touch pwned.txt}\n"
        "\\newwrite\\f\\immediate\\openout\\f=escape-ok.txt\\immediate\\write\\f{x}\\immediate\\closeout\\f\n"
        "Hello\\end{document}\n",
        encoding="utf-8",
    )
    engine = discover_engine("texlive", program="pdflatex")
    outcome = run_build(engine, build, program="pdflatex", bib_backend=None, timeout_s=60)
    log = (build / "main.log").read_bytes().decode("utf-8", "replace")
    assert "runsystem(touch pwned.txt)...disabled" in log
    assert not (build / "pwned.txt").exists() and outcome.returncode == 0 and (build / "main.pdf").is_file()
    # an absolute / parent write is refused by openout_any=p
    (build / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        f"\\newwrite\\f\\immediate\\openout\\f={tmp_path}/outside.txt\\immediate\\write\\f{{x}}\\immediate\\closeout\\f\n"
        "Hello\\end{document}\n",
        encoding="utf-8",
    )
    outcome = run_build(engine, build, program="pdflatex", bib_backend=None, timeout_s=60)
    assert not (tmp_path / "outside.txt").exists() and outcome.returncode != 0


@needs_tex
def test_timeout_kills_the_build(tmp_path: Path) -> None:
    build = tmp_path / "build"
    build.mkdir()
    (build / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\loop\\iftrue\\repeat\\end{document}\n", encoding="utf-8"
    )
    started = time.monotonic()
    outcome = run_build(
        discover_engine("texlive", program="pdflatex"),
        build,
        program="pdflatex",
        bib_backend=None,
        timeout_s=3,
    )
    assert outcome.timed_out and time.monotonic() - started < 30


def _write(folder: Path, rel: str, text: str) -> None:
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@needs_tex
def test_build_an_english_paper(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    svc = PaperService(workspace)
    paper = svc.create(
        title="Graph transfer & molecules",
        venue="venue/jcp",
        points=[paper_ws["point"]],
        authors=["Ada Lovelace"],
    )
    folder = workspace.root / paper.dir
    rid = paper_ws["for_paper"]
    (folder / "figures").mkdir()
    _png(folder / "figures" / "acc.png")
    write_provenance(
        folder / "figures" / "acc.png",
        script="analysis/plot_acc.py",
        ledger_entries=[],
        runs=[rid],
        inputs=svc.figure_inputs(),
    )
    svc.record_ai_use(
        paper.id,
        target="section",
        ref="sections/introduction.tex",
        model="anthropic:claude-x",
        action="revised",
    )
    _write(folder, "sections/introduction.tex", (
        "\\section{Introduction}\\label{sec:introduction}\n"
        f"Prior work [@{paper_ws['good']}] and a preprint [@{paper_ws['maybe']}, p. 3].\n"
        f"Our accuracy is \\ov{{{rid}.acc.s3}} with BLEU \\ovn{{{rid}.bleu.s3}}.\n"
        "\\begin{figure}[h]\\centering\\includegraphics[width=0.2\\linewidth]{figures/acc.png}"
        "\\caption{Accuracy.}\\label{fig:acc}\\end{figure}\n"
        "See Figure~\\ref{fig:acc} and \\todo{one more citation}.\n"
    ))  # fmt: skip
    result = svc.build(paper.id)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert result.stage == "done" and result.pages and result.pdf == f"{paper.dir}/build/main.pdf"
    assert (
        result.engine
        and result.engine["kind"] == "texlive"
        and result.bibliography == "natbib/plainnat (bibtex)"
    )
    assert result.todos == 6 and result.cited == [paper_ws["good"], paper_ws["maybe"]]
    assert any(w.code == "retraction_unknown" for w in result.warnings)
    built = (folder / "build" / "sections" / "introduction.tex").read_text(encoding="utf-8")
    assert f"\\citep{{{paper_ws['good']}}}" in built and f"\\citep[p.~3]{{{paper_ws['maybe']}}}" in built
    main = (folder / "main.tex").read_text(encoding="utf-8")
    assert main.startswith("% main.tex - GENERATED by Orange") and "Graph transfer \\& molecules" in main
    assert "\\section*{Declaration of generative AI use}" in main  # JCP: a section before the references
    bib = (folder / "library.bib").read_text(encoding="utf-8")
    assert paper_ws["good"] in bib and paper_ws["maybe"] in bib and paper_ws["gone"] not in bib
    disclosure = (folder / "submission" / "ai-disclosure.txt").read_text(encoding="utf-8")
    assert "anthropic:claude-x" in disclosure and "Introduction" in disclosure
    log = (folder / "build" / "main.log").read_bytes().decode("utf-8", "replace")
    assert f"\\orange@defvalue{{{rid}.acc.s3}}{{0.8134}}{{}}" in (folder / "orange-values.tex").read_text(
        encoding="utf-8"
    )
    assert "Fatal" not in log
    after = svc.get(paper.id)
    assert after.status == "draft" and after.last_build and after.last_build.ok  # a draft stays a draft
    assert svc.pdf_path(paper.id).is_file()
    # the figure changed after its provenance: the build stops before TeX
    _png(folder / "figures" / "acc.png")
    (folder / "figures" / "acc.png").write_bytes((folder / "figures" / "acc.png").read_bytes() + b"x")
    stopped = svc.build(paper.id)
    assert (
        not stopped.ok
        and stopped.stage == "figures"
        and stopped.errors[0].code == "figure_provenance_mismatch"
    )


@needs_tex
def test_unsafe_or_ungated_sources_never_reach_tex(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/method.tex",
        "\\section{Method}\n\\immediate\\write18{touch pwned}\\input{/etc/passwd}\n",
    )
    result = svc.build(paper.id)
    assert not result.ok and result.stage == "sanitize" and not (folder / "build").exists()
    assert {e.code for e in result.errors} == {"forbidden_command", "unsafe_path"}
    assert svc.get(paper.id).last_build.stage == "sanitize"
    _write(
        folder,
        "sections/method.tex",
        f"\\section{{Method}}\nAs [@{paper_ws['gone']}] said, \\ov{{R0999.acc}}.\n",
    )
    result = svc.build(paper.id)
    assert (
        not result.ok
        and result.stage == "prepare"
        and [(e.stage, e.code) for e in result.errors]
        == [
            ("citations", "retracted_citekey"),
            ("prepare", "unknown_value_key"),
        ]
    )
    # the macro itself stops TeX on an unknown key, too (defense in depth)
    _write(folder, "sections/method.tex", "\\section{Method}\nFine, but 95.3 is typed.\n")
    built = svc.build(paper.id)
    assert built.ok  # lint-numbers runs before the compile: unsourced numbers are warnings
    lint = [
        (w.stage, w.code, w.line, w.column, w.token) for w in built.warnings if w.code == "unsourced_number"
    ]
    assert lint == [("prepare", "unsourced_number", 2, 11, "95.3")]
    main = folder / "build" / "sections" / "method.tex"
    main.write_text("\\section{Method}\n\\ov{R0999.acc}\n", encoding="utf-8")
    engine = discover_engine("texlive", program="pdflatex")
    outcome = run_build(engine, folder / "build", program="pdflatex", bib_backend=None, timeout_s=60)
    report = parse_log((folder / "build" / "main.log").read_bytes().decode("utf-8", "replace"))
    assert outcome.returncode != 0 and [e.key for e in report.errors if e.kind == "unknown_value_key"] == [
        "R0999.acc"
    ]


@needs_xetex
def test_build_a_chinese_paper_with_gb7714(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    svc = PaperService(workspace)
    paper = svc.create(
        title="图神经网络的迁移",
        paper_language="zh-CN",
        type="survey",
        authors=["张三"],
        venue="venue/neurips",
    )
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        f"\\section{{引言}}\n已有工作[@{paper_ws['good']}]讨论了这个问题。\n\\orangedisclosure\n",
    )
    # NeurIPS requires a statement and nothing was recorded: the authors write their own
    with open(folder / "paper.toml", "a", encoding="utf-8") as fh:
        fh.write('\n[disclosure]\nstatement = "作者只用拼写检查工具检查了文字。"\n')
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert result.program == "xelatex"
    if result.bibliography_fallback:  # biblatex-gb7714-2015 missing: the documented fallback was used
        assert result.bibliography in ("gbt7714/gbt7714-numerical (bibtex)", "natbib/unsrtnat (bibtex)")
    else:
        assert result.bibliography == "biblatex/gb7714-2015 (biber)"
    assert not any(w.code == "disclosure_not_placed" for w in result.warnings)  # NeurIPS: in the method part
    disclosure = (folder / "disclosure.tex").read_text(encoding="utf-8")
    assert "作者只用拼写检查工具检查了文字。" in disclosure and "\\todo" not in disclosure
    assert not any(w.code == "disclosure_missing" for w in result.warnings)
    values = json.loads((folder / "values.json").read_text(encoding="utf-8"))
    assert values["values"] == []


@pytest.mark.needs_tex("xelatex", "biber")
def test_a_chinese_paper_builds_with_biber_and_gb7714_2015(
    workspace: Workspace, paper_ws: dict[str, Any]
) -> None:
    """The Chinese template's first choice, biblatex-gb7714-2015 with biber, no fallback, and every
    biber pass checked by the recorder like the TeX passes. The CI job ``tex`` installs biber; where
    biber does not start (the development Mac) this test is skipped (orange_core.testing_tex)."""
    svc = PaperService(workspace)
    paper = svc.create(title="图神经网络的迁移", paper_language="zh-CN", authors=["张三"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        f"\\section{{引言}}\n已有工作[@{paper_ws['good']}]讨论了这个问题。\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert result.program == "xelatex" and result.engine is not None and result.engine["kind"] == "texlive"
    assert result.bibliography == "biblatex/gb7714-2015 (biber)" and not result.bibliography_fallback
    assert result.cited == [paper_ws["good"]] and result.undefined_citations == 0


@needs_xetex
def test_a_chinese_paper_falls_back_to_gbt7714_when_biber_does_not_run(
    workspace: Workspace, paper_ws: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback every user without a working biber gets (the development Mac among them): biber
    counts as broken, so the Chinese template takes the gbt7714 BibTeX style, compiled for real with the
    recorder check of the BibTeX pass. The CI job ``tex`` installs a working biber, so without this test
    no CI job would compile the fallback."""
    import orange_core.papers.engine as engine_mod

    monkeypatch.setattr(engine_mod, "_program_works", lambda path: False)  # biber is the only probed program
    svc = PaperService(workspace)
    paper = svc.create(title="图神经网络的迁移", paper_language="zh-CN", authors=["张三"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        f"\\section{{引言}}\n已有工作[@{paper_ws['good']}]讨论了这个问题。\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert result.program == "xelatex" and result.engine is not None and result.engine["kind"] == "texlive"
    assert "biber" not in result.engine["programs"]
    assert result.bibliography == "gbt7714/gbt7714-numerical (bibtex)" and result.bibliography_fallback
    assert result.cited == [paper_ws["good"]] and result.undefined_citations == 0


@needs_tex
def test_an_english_paper_with_chinese_title_and_authors_builds(workspace: Workspace) -> None:
    """An English pdfLaTeX paper with a Chinese title, authors, affiliation, keyword, heading, bold
    text and a cited Chinese reference builds with CJKutf8 + the Arphic fonts: every character is
    printed once (Chinese in headings is normal weight, not poor-man's bold), nothing is lost, and the
    same sources give the same PDF."""
    missing = _missing_cjk_files()
    if missing:
        pytest.skip(f"the CJK fonts are not installed (kpsewhich misses {', '.join(missing)})")
    from orange_core.papers.visible import extract_visible_text

    Library.for_workspace(workspace).add(
        work("10.1000/zh", "图神经网络综述", retracted=False),
        citekey="zhang2024zh",
        verification=record("doi:10.1000/zh"),
    )
    svc = PaperService(workspace)
    paper = svc.create(
        title="图神经网络的迁移：臺灣",
        authors=[{"name": "张三", "affiliation": "清华大学"}, {"name": "李玥昇"}],
        keywords=["迁移学习方法"],
    )
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{引言}\n这是中文段落，包含\\textbf{粗体}。已有工作[@zhang2024zh]。\n",
    )
    first, second, pdf = _two_builds(svc, paper.id, folder)
    assert first.program == second.program == "pdflatex"
    assert second.pdf_sha256 == first.pdf_sha256
    text = extract_visible_text(pdf).text
    for part in (
        "图神经网络的迁移：臺灣", "张三", "清华大学", "李玥昇", "迁移学习方法", "引言", "粗体", "图神经网络综述",
    ):
        assert part in text, (part, text)
    assert "引引" not in text and "粗粗" not in text  # normal weight, each glyph once per occurrence
    log = (folder / "build" / "main.log").read_bytes().decode("utf-8", "replace")
    assert "Missing character" not in log


@needs_tex
def test_chinese_in_a_formula_is_never_a_wrong_glyph(workspace: Workspace) -> None:
    missing = _missing_cjk_files()
    if missing:
        pytest.skip(f"the CJK fonts are not installed (kpsewhich misses {', '.join(missing)})")
    from orange_core.papers.visible import extract_visible_text

    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    section = "sections/introduction.tex"
    _write(folder, section, "\\section{Introduction}\nLoss $L_{训练}$\n")
    result = svc.build(paper.id, timeout_s=300)
    assert not result.ok and result.pdf is None
    assert [(e.code, e.key, e.file, e.line) for e in result.errors] == [
        ("missing_character", "训 (U+8BAD)", f"{paper.dir}/{section}", 2)
    ]
    _write(folder, section, "\\section{Introduction}\nLoss $\\text{训练}$\n")
    fixed = svc.build(paper.id, timeout_s=300)
    assert fixed.ok, [e.model_dump() for e in fixed.errors]
    assert "训练" in extract_visible_text(folder / "build/main.pdf").text


@needs_tex
def test_chinese_in_labels_links_and_uppercase_builds(workspace: Workspace) -> None:
    missing = _missing_cjk_files()
    if missing:
        pytest.skip(f"the CJK fonts are not installed (kpsewhich misses {', '.join(missing)})")
    from orange_core.papers.visible import extract_visible_text

    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{Introduction}\n\\subsection{方法}\\label{sec:方法}\nSee \\ref{sec:方法}. "
        "\\href{https://example.org/中文}{English site}. \\MakeUppercase{abc 中}\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    text = extract_visible_text(folder / "build/main.pdf").text
    assert "方法" in text and "English site" in text and "ABC 中" in text and "??" not in text, text


@needs_xetex
def test_chinese_todos_in_text_formulas_and_headings(workspace: Workspace) -> None:
    from orange_core.papers.visible import extract_visible_text

    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", paper_language="zh-CN", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{引言}\n正文 \\todo{一} $x_{\\todo{二}}$ "
        "\\begin{align} \\todo{三} & = \\todo{四} \\end{align} \\subsection{题 \\todo{五}}\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    text = extract_visible_text(folder / "build/main.pdf").text
    assert all(c in text for c in "一二三四五"), text


@needs_tex
@pytest.mark.parametrize("case", ["author", "hangul_section", "viet_section"])
def test_a_character_no_font_has_is_reported(workspace: Workspace, case: str) -> None:
    """A character no font can print fails the build (no PDF) and is named with its place: an author
    name (paper.toml), a Hangul character in a section of a paper with a Chinese title, and a Vietnamese
    character in a section of a purely English paper (no CJK support loaded)."""
    missing = _missing_cjk_files()
    if missing:
        pytest.skip(f"the CJK fonts are not installed (kpsewhich misses {', '.join(missing)})")
    svc = PaperService(workspace)
    if case == "author":
        paper = svc.create(title="Graph transfer", authors=[{"name": "李喆"}])
        folder = workspace.root / paper.dir
        result = svc.build(paper.id, timeout_s=300)
        assert not result.ok and result.pdf is None
        errs = [e for e in result.errors if e.code == "missing_character"]
        assert len(errs) == 1, [e.model_dump() for e in result.errors]
        assert errs[0].key == "喆 (U+5586)"
        assert errs[0].file is not None and errs[0].file.endswith("paper.toml")
    elif case == "hangul_section":
        paper = svc.create(title="图神经网络", authors=["张三"])
        folder = workspace.root / paper.dir
        _write(folder, "sections/introduction.tex", "\\section{Introduction}\n한\n")
        result = svc.build(paper.id, timeout_s=300)
        assert not result.ok and result.pdf is None
        errs = [e for e in result.errors if e.code == "missing_character"]
        assert len(errs) == 1, [e.model_dump() for e in result.errors]
        assert errs[0].key == "한 (U+D55C)"
        assert errs[0].file == f"{paper.dir}/sections/introduction.tex"
        assert errs[0].line == 2
    else:  # viet_section: a purely English paper, so no CJK support is loaded
        paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
        folder = workspace.root / paper.dir
        _write(folder, "sections/introduction.tex", "\\section{Introduction}\nạ\n")
        result = svc.build(paper.id, timeout_s=300)
        assert not result.ok and result.pdf is None
        errs = [e for e in result.errors if e.code == "missing_character"]
        assert len(errs) == 1, [e.model_dump() for e in result.errors]
        assert errs[0].key == "ạ (U+1EA1)"
        assert errs[0].file == f"{paper.dir}/sections/introduction.tex"
        assert errs[0].line == 2


@needs_xetex
def test_a_chinese_paper_never_loses_a_character(workspace: Workspace) -> None:
    """A zh-CN paper (XeLaTeX, its own fonts) builds with an English title and authors; a character its
    fonts lack (𒀀) is an error naming the section and line — never a silent gap in the PDF."""
    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", paper_language="zh-CN", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(folder, "sections/introduction.tex", "\\section{引言}\n这是中文。\n")
    first = svc.build(paper.id, timeout_s=300)
    assert first.ok, [e.model_dump() for e in first.errors]
    assert first.program == "xelatex"
    _write(folder, "sections/introduction.tex", "\\section{引言}\n这是中文𒀀。\n")
    result = svc.build(paper.id, timeout_s=300)
    assert not result.ok and result.pdf is None
    assert not (folder / "build/main.pdf").exists()
    errs = [e for e in result.errors if e.code == "missing_character"]
    assert len(errs) == 1, [e.model_dump() for e in result.errors]
    assert errs[0].key == "𒀀 (U+12000)"
    assert errs[0].file == f"{paper.dir}/sections/introduction.tex"
    assert errs[0].line == 2


@needs_tex
def test_overfull_hbox_quoting_missing_character_builds(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="TeX Log Analysis", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{Intro}\n"
        "\\texttt{Missing character: There is no X (U+0058) in font VeryLongExampleFontName01234567890123456789!}\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert (folder / "build/main.pdf").is_file()


@needs_tex
def test_english_paper_with_non_printed_cjk_builds_without_cjk_preamble(workspace: Workspace) -> None:
    from orange_core.papers.cjk import CJK_PREAMBLE
    from orange_core.papers.visible import extract_visible_text

    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{Intro}\\label{sec:方法}\n"
        "See Section~\\ref{sec:方法}, page~\\pageref{sec:方法}, \\autoref{sec:方法}, \\nameref{sec:方法}, "
        "and \\href{https://example.org/中文}{English site}.\n"
        "\\begin{equation}\\label{eq:公式} x = 1 \\end{equation}\n"
        "Equation~\\eqref{eq:公式}.\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    assert CJK_PREAMBLE not in (folder / "main.tex").read_text(encoding="utf-8")
    text = extract_visible_text(folder / "build/main.pdf").text
    assert "English site" in text and "??" not in text, text


@needs_tex
def test_plane_error_on_a_mixed_line_names_the_lost_character(workspace: Workspace) -> None:
    missing = _missing_cjk_files()
    if missing:
        pytest.skip(f"the CJK fonts are not installed (kpsewhich misses {', '.join(missing)})")
    svc = PaperService(workspace)
    paper = svc.create(title="图神经网络", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(folder, "sections/introduction.tex", "\\section{Intro}\nStep ① and then ⓐ.\n")
    result = svc.build(paper.id, timeout_s=300)
    assert not result.ok and result.pdf is None
    errs = [e for e in result.errors if e.code == "missing_character"]
    assert len(errs) == 1, [e.model_dump() for e in result.errors]
    assert (errs[0].file, errs[0].line, errs[0].key) == (
        f"{paper.dir}/sections/introduction.tex",
        2,
        "ⓐ (U+24D0)",
    )


@needs_tex
def test_cited_unicode_doi_is_percent_encoded_in_pdf(workspace: Workspace) -> None:
    from orange_core.literature.model import WorkType
    from orange_core.papers.visible import extract_visible_text

    entry_work = work("10.1000/中文", "Graph transfer", retracted=False).model_copy(
        update={"type": WorkType.JOURNAL_ARTICLE}
    )
    Library.for_workspace(workspace).add(
        entry_work,
        citekey="unicode2024doi",
        verification=record("doi:10.1000/中文"),
    )
    svc = PaperService(workspace)
    paper = svc.create(title="Graph transfer", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(folder, "sections/introduction.tex", "\\section{Intro}\nPrior work [@unicode2024doi].\n")
    result = svc.build(paper.id, timeout_s=300)
    assert result.ok, [e.model_dump() for e in result.errors]
    text = extract_visible_text(folder / "build/main.pdf").text
    assert "10.1000/%E4%B8%AD%E6%96%87" in text and "äÿ" not in text, text


@needs_xetex
def test_xelatex_tracinglostchars_uses_reported_line(workspace: Workspace) -> None:
    import shutil

    from orange_core.papers.templates import get_template

    tpl = get_template(None, "article-zh-cn")
    custom = workspace.root / ".orange" / "templates" / "zh-trace"
    shutil.copytree(tpl.root, custom)
    (custom / "template.toml").write_text(
        (custom / "template.toml").read_text(encoding="utf-8").replace('id = "article-zh-cn"', 'id = "zh-trace"'),
        encoding="utf-8",
    )
    main = custom / tpl.spec.main
    main.write_text(
        main.read_text(encoding="utf-8").replace("\\begin{document}", "\\tracinglostchars=3\n\\begin{document}"),
        encoding="utf-8",
    )
    svc = PaperService(workspace)
    paper = svc.create(title="测试", paper_language="zh-CN", template="zh-trace", authors=["张三"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{引言}\n第一行。\n\\href{https://example.org/𒀀}{link}.\n第四行出错：𒀀\n",
    )
    result = svc.build(paper.id, timeout_s=300)
    assert not result.ok and result.pdf is None
    errs = [e for e in result.errors if e.code == "missing_character"]
    assert len(errs) == 1, [e.model_dump() for e in result.errors]
    assert (errs[0].file, errs[0].line, errs[0].key) == (
        f"{paper.dir}/sections/introduction.tex",
        4,
        "𒀀 (U+12000)",
    )


INPUTS = FigureInputs(
    runs={"R0001": "for_paper", "R0002": "void"}, entries={"led_1": "R0001", "led_2": "R0002"}
)


def test_figure_provenance_rules(tmp_path: Path) -> None:
    img = tmp_path / "f.png"
    _png(img)

    def check(**kw: Any) -> Any:
        return check_figure("figures/f.png", img, inputs=INPUTS, **kw)

    assert check().code == "figure_provenance_missing"
    prov = write_provenance(img, script="plot.py", ledger_entries=["led_1"], runs=["R0001"], inputs=INPUTS)
    assert prov.name == "f.png.provenance.json" and check() is None
    assert check(image_bytes=img.read_bytes() + b"x").code == "figure_provenance_mismatch"  # the bytes read
    data = json.loads(prov.read_text(encoding="utf-8"))
    for generator, code in (
        ("dall-e-3", "figure_generated"),
        ("stable-diffusion", "figure_generated"),
        ("photoshop", "figure_provenance_invalid"),
    ):
        prov.write_text(json.dumps({**data, "generator": generator}), encoding="utf-8")
        assert check().code == code
    prov.write_text(json.dumps({**data, "generator": "code", "script": None}), encoding="utf-8")
    assert check().detail == "script"
    # code figures come from code over the ledger: a link to existing, not void entries or runs
    for entries, runs, detail in (
        ([], [], "ledger_no_ledger_link"),
        (["led_9"], [], "ledger_unknown_entry"),
        ([], ["R0009"], "ledger_unknown_run"),
        ([], ["R0002"], "ledger_void_run"),
        (["led_2"], [], "ledger_void_run"),
    ):
        prov.write_text(json.dumps({**data, "ledger_entries": entries, "runs": runs}), encoding="utf-8")
        assert check().detail == detail
        with pytest.raises(FigureInputsInvalid) as info:
            write_provenance(img, script="plot.py", ledger_entries=entries, runs=runs, inputs=INPUTS)
        assert info.value.details["reason"] == detail.removeprefix("ledger_")
    prov.write_text(json.dumps({**data, "generator": "author", "script": None, "runs": []}), encoding="utf-8")
    assert check() is None  # an illustration the author drew
    prov.write_text("{broken", encoding="utf-8")
    assert check().code == "figure_provenance_invalid"


# ============================================================================================
# the recorder barrier: what TeX read and wrote, whatever the source looked like
# ============================================================================================


def test_check_records_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    paper = tmp_path / "paper"
    build = paper / "build"
    (build / "sections").mkdir(parents=True)
    tree = tmp_path / "texlive"
    (tree / "tex").mkdir(parents=True)
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    record = tmp_path / "pass-001.fls"
    record.write_text(
        f"PWD {build}\nINPUT main.tex\nINPUT ./sections/a.tex\nINPUT {tree}/tex/x.sty\nINPUT {fonts}/f.otf\n"
        f"INPUT /dev/null\nINPUT ../paper.toml\nINPUT sections/../../secret.txt\nINPUT {tmp_path}/other/s.txt\n"
        "INPUT main.tex\nOUTPUT main.aux\nOUTPUT main.pdf\nOUTPUT sections/a.aux\nOUTPUT orange-values.tex\n"
        "OUTPUT ../escape.txt\nOUTPUT main.fls\n",
        encoding="utf-8",
    )
    found = check_records([record], build_dir=build, paper_dir=paper, trees=[tree], fonts=[fonts])
    assert [(v.kind, v.path) for v in found] == [
        ("read", "~/paper/paper.toml"),  # the paper folder outside build/ is not a TeX tree
        ("read", "~/paper/secret.txt"),
        ("read", "~/other/s.txt"),
        ("write", "~/paper/build/orange-values.tex"),  # never rewrite the next pass's input
        ("write", "~/paper/escape.txt"),
        ("write", "~/paper/build/main.fls"),
    ]
    # a "tree" that is the home folder (or contains it, or the paper) allows nothing
    assert (
        check_records([record], build_dir=build, paper_dir=paper, trees=[tmp_path], fonts=[])[0].kind
        == "read"
    )


def _tex_reads_anywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run TeX as every TeX Live since 2026 does, whatever ``openin_any`` says: it reads absolute and
    ``..`` paths. Older ones (TeX Live 2025 and before, e.g. the CI ``tex`` job's Ubuntu) still refuse such names under
    ``openin_any=p`` before reading; the recorder check must stop a read either way, so the tests of
    the check make every TeX read them (``openin_any=a``)."""
    import orange_core.papers.engine as engine_mod

    real = engine_mod.tex_env

    def tex_env_reading_anywhere(*args: Any, **kwargs: Any) -> dict[str, str]:
        return {**real(*args, **kwargs), "openin_any": "a"}

    monkeypatch.setattr(engine_mod, "tex_env", tex_env_reading_anywhere)


@needs_tex
@pytest.mark.parametrize("latexmk", [True, False])
def test_the_recorder_file_of_every_pass_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, latexmk: bool
) -> None:
    """A file read only in the first pass is gone from the last pass's main.fls."""
    _tex_reads_anywhere(monkeypatch)
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-FIRST-PASS\n", encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    (build / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        f"\\makeatletter\\@ifundefined{{r@done}}{{\\input{{{secret}}}}}{{}}\\makeatother\n"
        "\\section{A}\\label{done} x\\end{document}\n",
        encoding="utf-8",
    )
    engine = discover_engine("texlive", program="pdflatex")
    if not latexmk:
        engine = TexEngine(
            kind="texlive", programs={k: v for k, v in engine.programs.items() if k != "latexmk"}
        )
    record = tmp_path / "record"
    record.mkdir()
    outcome = run_build(engine, build, program="pdflatex", bib_backend=None, timeout_s=60, record_dir=record)
    assert outcome.returncode == 0, outcome.stderr_tail
    passes = sorted(record.glob("*.fls"))
    assert len(passes) >= 2
    kwargs: dict[str, Any] = {"build_dir": build, "paper_dir": tmp_path / "paper", "trees": tex_trees(engine)}
    assert check_records([build / "main.fls"], **kwargs) == []  # the last pass read nothing outside
    found = check_records(passes, **kwargs)
    assert [(v.kind, Path(v.path).name) for v in found] == [("read", "secret.txt")]


@needs_tex
@pytest.mark.parametrize("openin", ["ignored", "as installed"])
def test_the_recorder_stops_reads_the_sanitizer_missed(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openin: str
) -> None:
    """``ignored``: TeX reads the absolute path (TeX Live 2026 and later, ``_tex_reads_anywhere``) and
    the recorder check stops the build. ``as installed``: the installed TeX Live as it is — one before
    2026 refuses the absolute name under ``openin_any=p`` and the build fails without reading it."""
    import orange_core.papers.sanitize as sanitize_mod

    if openin == "ignored":
        _tex_reads_anywhere(monkeypatch)
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET-OUTSIDE-PAPER-42\n", encoding="utf-8")
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder,
        "sections/introduction.tex",
        f"\\section{{Intro}}\n\\begin{{input}}{{{secret}}}\\end{{input}}\n",
    )
    refused_first = svc.build(paper.id)
    assert refused_first.stage == "sanitize" and "forbidden_environment" in {
        e.code for e in refused_first.errors
    }
    # a sanitizer bypass nobody knows yet: the recorder check still stops the build
    monkeypatch.setattr(sanitize_mod, "sanitize_text", lambda *args, **kwargs: [])
    result = svc.build(paper.id)
    assert not result.ok and result.stage == "compile" and result.pdf is None
    assert svc.get(paper.id).last_build is not None and not svc.get(paper.id).last_build.ok
    codes = [e.code for e in result.errors]
    if openin == "ignored" or "read_outside_build" in codes:  # TeX read it
        assert codes == ["read_outside_build"] and "secret.txt" in (result.errors[0].detail or "")
        assert result.log is None and not (folder / "build").exists()
    else:  # kpathsea refused the name (openin_any=p before TeX Live 2026): nothing of it was read
        assert codes and "read_outside_build" not in codes
        files = [p for p in (folder / "build").rglob("*") if p.is_file()]
        assert files and not [p for p in files if b"SECRET-OUTSIDE" in p.read_bytes()]


def test_engines_without_a_read_barrier_are_refused(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.papers.service as service_mod

    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    monkeypatch.setattr(
        service_mod,
        "discover_engine",
        lambda *a, **k: TexEngine(kind="tectonic", tectonic="/nonexistent/tectonic"),
    )
    result = svc.build(paper.id, engine="tectonic")
    assert not result.ok and [(e.code, e.detail) for e in result.errors] == [
        ("inputs_unverified", "tectonic")
    ]
    assert not (workspace.root / paper.dir / "build" / "main.pdf").exists()


@pytest.mark.parametrize(
    "body",
    [
        "\\begin{input}{SECRET}\\end{input}",
        "Percent: \\verb|%|\\input{SECRET}",
        "\\tableofcontents \\addcontentsline{toc}{section}{\\string\\i nput\\string{SECRET\\string}}",
        "\\begin{gdef}\\ov#1{FAKE-95.3}\\end{gdef}",
        "\\verb|%|\\begin{filecontents}[overwrite]{orange-values.tex}x\\end{filecontents}",
    ],
)
def test_review_exploits_never_reach_tex(workspace: Workspace, tmp_path: Path, body: str) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET\n", encoding="utf-8")
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    _write(
        folder, "sections/introduction.tex", "\\section{Intro}\n" + body.replace("SECRET", str(secret)) + "\n"
    )
    result = svc.build(paper.id)
    assert not result.ok and result.stage == "sanitize" and not (folder / "build").exists()


@needs_tex
def test_submittable_follows_the_sources(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="A position", type="position", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    toml = svc.read_toml(paper.id)
    for name in toml.sections:
        head = "" if name == "abstract" else f"\\section{{{name.title()}}}\\label{{sec:{name}}}\n"
        _write(
            folder, f"sections/{name}.tex", head + "We argue a point; see Section~\\ref{sec:introduction}.\n"
        )
    _write(folder, "outline.md", "# Outline\n- We argue a point.\n")
    svc.mark(paper.id, "confirm-outline")
    first = svc.build(paper.id)
    assert first.ok and first.undefined_references == 0, [e.model_dump() for e in first.errors]
    # the pre-submission self-check is a gate too (docs/dev/WRITING.md part 3): here the authors waive it
    assert svc.gates(paper.id) == [{"gate": "review_missing"}]
    svc.accept_review(paper.id, reason="reviewed by the co-authors")
    assert svc.gates(paper.id) == []
    marked = svc.mark(paper.id, "submittable")
    assert marked.status == "submittable" and marked.submitted_sources_sha256 == first.sources_sha256
    assert "failing_gates" in svc.detail(paper.id) and svc.detail(paper.id)["failing_gates"] == []
    # the PDF route serves only the PDF of the last successful build
    pdf = svc.pdf_path(paper.id)
    pdf.write_bytes(pdf.read_bytes() + b"%changed\n")
    with pytest.raises(PaperNotFound):
        svc.pdf_path(paper.id)
    # a hand edit: show lists the gate it fails now; the next build moves the paper back to revising
    _write(
        folder,
        "sections/introduction.tex",
        "\\section{Introduction}\\label{sec:introduction}\nSee \\ref{sec:nowhere}.\n",
    )
    assert {g["gate"] for g in svc.detail(paper.id)["failing_gates"]} == {"build_outdated"}
    second = svc.build(paper.id)
    after = svc.get(paper.id)
    assert second.ok and second.undefined_references >= 1 and after.status == "revising"
    change = [e for e in workspace.events.read_all() if e.type == "paper.status_changed"][-1]
    assert change.data["reason"] == "sources_changed" and change.data["to"] == "revising"
    assert {g["gate"] for g in svc.gates(paper.id)} == {"undefined_references"}  # ?? in the PDF


# ============================================================================================
# reproducible builds; a build step that runs twice (steps are at least once)
# ============================================================================================

# lualatex alone is not LuaLaTeX: Debian's texlive-latex-base links it without luaotfload
# (texlive-luatex), and then every LuaLaTeX run fails.
needs_luatex = pytest.mark.needs_tex("lualatex", "luaotfload-tool")


def test_the_tex_environment_fixes_the_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """``SOURCE_DATE_EPOCH`` / ``FORCE_SOURCE_DATE`` come only from Orange (never the user's shell), and
    reach a Docker build too."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1")
    monkeypatch.setenv("FORCE_SOURCE_DATE", "0")
    engine = TexEngine(kind="texlive", programs={"pdflatex": "/opt/tex/bin/pdflatex"})
    plain = tex_env(engine, None)
    assert "SOURCE_DATE_EPOCH" not in plain and "FORCE_SOURCE_DATE" not in plain
    env = tex_env(engine, None, source_date_epoch=1_764_400_000)
    assert env["SOURCE_DATE_EPOCH"] == "1764400000" and env["FORCE_SOURCE_DATE"] == "1"
    docker = TexEngine(kind="docker", docker="/usr/bin/docker", image=DEFAULT_DOCKER_IMAGE)
    (argv,) = build_argv(
        docker, program="pdflatex", bib_backend=None, workdir=Path("/w"), source_date_epoch=1_764_400_000
    )
    assert "SOURCE_DATE_EPOCH=1764400000" in argv and "FORCE_SOURCE_DATE=1" in argv
    assert argv.index("FORCE_SOURCE_DATE=1") < argv.index(DEFAULT_DOCKER_IMAGE)
    for bad in (-1, True, "1764400000"):
        with pytest.raises(ValueError):
            tex_env(engine, None, source_date_epoch=bad)  # type: ignore[arg-type]


def test_a_build_runs_tex_at_the_papers_creation_time(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.papers.build as build_mod
    import orange_core.papers.service as service_mod
    from orange_core.papers.engine import RunOutcome

    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    seen: list[Any] = []

    def run(*args: Any, **kwargs: Any) -> RunOutcome:
        seen.append(kwargs.get("source_date_epoch"))
        return RunOutcome(returncode=1)

    engine = TexEngine(kind="texlive", programs={"pdflatex": "/t/pdflatex"})
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)
    monkeypatch.setattr(build_mod, "run_build", run)
    svc.build(paper.id)
    created = svc.get(paper.id).created_at
    assert created is not None and seen == [int(created.timestamp())]  # recorded with the paper: no clock


def _fake_tex(monkeypatch: pytest.MonkeyPatch, pdfs: list[bytes]) -> None:
    """TeX replaced by a stand-in that writes the next of ``pdfs`` as ``build/main.pdf``."""
    import hashlib

    import orange_core.papers.service as service_mod
    from orange_core.papers.build import BuildResult

    engine = TexEngine(kind="texlive", programs={"latexmk": "/t/latexmk", "pdflatex": "/t/pdflatex"})
    monkeypatch.setattr(service_mod, "discover_engine", lambda *a, **k: engine)

    def compile_build(prepared: Any, tex: TexEngine, build: Path, *, timeout_s: float) -> BuildResult:
        data = pdfs.pop(0)
        (build / "main.pdf").write_bytes(data)
        return BuildResult(
            ok=True, stage="done", paper=prepared.paper_id, engine=tex.as_json(), program="pdflatex",
            template=prepared.template.id, bibliography=prepared.bib.label,
            pdf=f"{prepared.rel_dir}/build/main.pdf", pdf_sha256=hashlib.sha256(data).hexdigest(), pages=1,
            sources_sha256=prepared.sources_sha256,
            duration_ms=1000 + len(pdfs),  # the time a build takes differs from run to run
        )  # fmt: skip

    monkeypatch.setattr(service_mod, "compile_build", compile_build)


def _built(ws: Workspace) -> list[str | None]:
    return [e.idem for e in ws.events.read_all() if e.type == "paper.built"]


def test_a_build_step_executed_again_records_what_build_holds(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A durable job's build step that runs again (a crash after it recorded its build, before its
    checkpoint) builds again. The same bytes keep the record; other bytes are recorded too — under
    ``<key>:rev<n>`` —, so that the last recorded build describes ``build/main.pdf`` and it is served."""
    import hashlib

    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    key = "J0001:a0:b0:build"
    a, b = b"%PDF-1.5\n% first build\n%%EOF\n", b"%PDF-1.5\n% another TeX\n%%EOF\n"
    _fake_tex(monkeypatch, [a, a, b, b, a, a, a, a])
    assert svc.build(paper.id, idem=key).ok
    assert svc.build(paper.id, idem=key).ok  # executed again, the same bytes: recorded once
    assert _built(workspace) == [key] and svc.pdf_path(paper.id).read_bytes() == a
    again = svc.build(paper.id, idem=key)  # executed again, other bytes
    assert again.pdf_sha256 == hashlib.sha256(b).hexdigest()
    assert svc.pdf_path(paper.id).read_bytes() == b  # served, not "has no built PDF"
    assert svc.get(paper.id).last_build.pdf_sha256 == again.pdf_sha256  # type: ignore[union-attr]
    keys = _built(workspace)
    assert len(keys) == 2 and keys[0] == key and (keys[1] or "").startswith(f"{key}:rev"), keys
    svc.build(paper.id, idem=key)  # b once more: nothing new
    assert len(_built(workspace)) == 2
    svc.build(paper.id, idem=key)  # back to the first bytes: the record follows build/ again
    assert len(_built(workspace)) == len(set(_built(workspace))) == 3
    assert svc.pdf_path(paper.id).read_bytes() == a
    # a user's own builds (no key) are each recorded, also when they give the same PDF
    svc.build(paper.id)
    svc.build(paper.id)
    assert _built(workspace)[3:] == [None, None]
    # a build the user started meanwhile with the same PDF: the step executed again adds nothing
    svc.build(paper.id, idem=key)
    assert len(_built(workspace)) == 5 and svc.pdf_path(paper.id).read_bytes() == a


def test_a_build_step_executed_again_after_a_fix_records_the_new_outcome(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first execution's build stopped before TeX; the authors fixed the section before the step ran
    again: the successful build is recorded and its PDF served."""
    svc = PaperService(workspace)
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    key = "J0001:a0:b0:build"
    _write(folder, "sections/method.tex", "\\section{Method}\n\\input{/etc/passwd}\n")
    _fake_tex(monkeypatch, [b"%PDF-1.5\n%%EOF\n"])
    first = svc.build(paper.id, idem=key)
    assert not first.ok and first.stage == "sanitize"
    _write(folder, "sections/method.tex", "\\section{Method}\nFixed.\n")
    assert svc.build(paper.id, idem=key).ok
    assert svc.pdf_path(paper.id).is_file()
    assert len(_built(workspace)) == 2 and svc.get(paper.id).last_build.ok  # type: ignore[union-attr]


def _two_builds(svc: PaperService, paper_id: str, folder: Path) -> tuple[Any, Any, bytes]:
    first = svc.build(paper_id, timeout_s=300)
    assert first.ok, [e.model_dump() for e in first.errors]
    pdf = (folder / "build" / "main.pdf").read_bytes()
    time.sleep(1.2)  # TeX's clock counts seconds: without SOURCE_DATE_EPOCH the dates would differ
    second = svc.build(paper_id, timeout_s=300)
    assert second.ok, [e.model_dump() for e in second.errors]
    return first, second, pdf


def _trailer_id(pdf: bytes) -> tuple[str, str]:
    import io

    from pypdf import PdfReader

    def raw(value: Any) -> bytes:  # pypdf decodes a string it can read as text
        return bytes(getattr(value, "original_bytes", value))

    first, second = PdfReader(io.BytesIO(pdf)).trailer["/ID"]
    return raw(first).hex(), raw(second).hex()


@needs_tex
@pytest.mark.parametrize(
    ("language", "program"),
    [("en", "pdflatex"), pytest.param("zh-CN", "xelatex", marks=needs_xetex)],
)
def test_the_same_sources_build_the_same_pdf(
    workspace: Workspace, paper_ws: dict[str, Any], language: str, program: str
) -> None:
    """Byte for byte, with the English (pdfLaTeX) and the Chinese (XeLaTeX) template: a fixed trailer
    ``/ID`` from ``main.tex`` and the paper's creation time for every date TeX writes or prints."""
    import io

    from orange_core.papers.visible import extract_visible_text
    from pypdf import PdfReader

    svc = PaperService(workspace)
    zh = language == "zh-CN"
    paper = svc.create(title="图迁移" if zh else "Graph transfer", paper_language=language,
                       authors=["张三" if zh else "Ada Lovelace"])  # fmt: skip
    folder = workspace.root / paper.dir
    cite = f"[@{paper_ws['good']}]"
    _write(folder, "sections/introduction.tex",
           f"\\section{{引言}}\n已有工作{cite}。写于 \\today。\n" if zh
           else f"\\section{{Introduction}}\nPrior work {cite}. Written on \\today.\n")  # fmt: skip
    first, second, pdf = _two_builds(svc, paper.id, folder)
    assert first.program == second.program == program
    assert second.pdf_sha256 == first.pdf_sha256 and (folder / "build" / "main.pdf").read_bytes() == pdf
    one, two = _trailer_id(pdf)
    assert one == two and len(one) == 32  # a /ID is still written (PDF 2.0 requires one)
    created = svc.get(paper.id).created_at
    assert created is not None
    created = created.astimezone(UTC)
    metadata = PdfReader(io.BytesIO(pdf)).metadata
    assert metadata is not None and str(metadata["/CreationDate"]).startswith(f"D:{created:%Y%m%d%H%M%S}")
    if not zh:  # \today is the paper's creation date too (FORCE_SOURCE_DATE=1)
        text = " ".join(extract_visible_text(pdf).text.split())
        assert f"Written on {created:%B} {created.day}, {created.year}" in text, text
    # other sources: another PDF and another /ID
    intro = folder / "sections" / "introduction.tex"
    intro.write_text(intro.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
    changed = svc.build(paper.id, timeout_s=300)
    assert changed.ok and changed.pdf_sha256 != first.pdf_sha256
    assert _trailer_id((folder / "build" / "main.pdf").read_bytes())[0] != one


@needs_luatex
def test_lualatex_builds_the_same_pdf_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The LuaTeX branch of the fixed ``/ID`` (``\\pdfvariable trailerid``) and ``SOURCE_DATE_EPOCH``, at the
    engine (no built-in template uses LuaLaTeX; luaotfload's font cache lies outside ``build/``, which the
    recorder check of a paper build refuses). luaotfload opens Unicode data files by absolute path
    (``ScriptExtensions.txt``), which TeX Live before 2026 refuses under ``openin_any=p``: LuaLaTeX stops
    at load time there (seen on the CI ``tex`` job, TeX Live 2025). The test is about reproducibility,
    so it runs TeX as TeX Live 2026 does (:func:`_tex_reads_anywhere`)."""
    _tex_reads_anywhere(monkeypatch)
    from orange_core.papers.build import pdf_id_tex
    from orange_core.papers.visible import extract_visible_text

    pdf_id = "00112233445566778899aabbccddeeff"
    pdfs: list[bytes] = []
    for name in ("one", "two"):
        build = tmp_path / name
        build.mkdir()
        (build / "main.tex").write_text(
            "\\documentclass{article}\n"
            + pdf_id_tex(pdf_id)
            + "\\begin{document}\nWritten on \\today.\n\\end{document}\n",
            encoding="utf-8",
        )
        engine = discover_engine("texlive", program="lualatex")
        outcome = run_build(engine, build, program="lualatex", bib_backend=None, timeout_s=300,
                            source_date_epoch=1_700_000_000)  # fmt: skip
        assert outcome.returncode == 0, outcome.stdout_tail[-2000:]
        pdfs.append((build / "main.pdf").read_bytes())
        time.sleep(1.2)
    assert pdfs[0] == pdfs[1]
    assert _trailer_id(pdfs[0]) == (pdf_id, pdf_id)
    assert "November 14, 2023" in " ".join(extract_visible_text(pdfs[0]).text.split())


def test_read_only_build_refused(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T")
    workspace.read_only = True
    workspace.events.read_only = True
    with pytest.raises(ReadOnlyWorkspace):
        svc.build(paper.id)
