from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
from orange_core.literature.library import LibraryEntry
from orange_core.papers import word
from orange_core.papers.aiuse import Disclosure
from orange_core.papers.build import Prepared
from orange_core.papers.cite import CiteReport
from orange_core.papers.errors import PandocNotFound, WordOptionInvalid
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import BibConfig
from orange_core.papers.values import ValuesResult
from orange_core.papers.wordtex import WordSource, flatten


def make_docx(paragraphs: list[str]) -> bytes:
    import io

    body = "".join("<w:p><w:r><w:t>" + escape(text) + "</w:t></w:r></w:p>" for text in paragraphs)
    document = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
    return output.getvalue()


def make_prepared(tmp_path: Path, body: str) -> Prepared:
    toml = PaperToml(id="W0001", title="A test paper", paper_language="en", authors=[{"name": "Ada Lovelace"}], sections=["main"])
    return Prepared(
        paper_id="W0001", paper_dir=tmp_path, rel_dir="papers/W0001", toml=toml,
        template=SimpleNamespace(id="article-test"),
        bib=BibConfig(backend="bibtex", package="natbib", style="plainnat", cite_command="\\citep"),
        bib_fallback=False, values=ValuesResult(), cite=CiteReport(), sanitize=SimpleNamespace(),
        disclosure=Disclosure(include=False, required=None), sources={"sections/main.tex": body}, sources_sha256="abc123",
    )


def program(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_find_pandoc_version_and_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = program(tmp_path / "pandoc", "#!/bin/sh\necho 'pandoc 3.9.0.2'\necho 'Features: +server +lua'\n")
    info = word.find_pandoc(lambda _: good)
    assert info.version == (3, 9, 0, 2)
    assert info.lua is True
    old = program(tmp_path / "old", "#!/bin/sh\necho 'pandoc 3.0'\necho 'Features: +server +lua'\n")
    with pytest.raises(PandocNotFound) as caught:
        word.find_pandoc(lambda _: old)
    assert caught.value.details["reason"] == "too_old"
    assert caught.value.details["minimum"] == "3.1"
    no_lua = program(tmp_path / "nolua", "#!/bin/sh\necho 'pandoc 3.1.3'\necho 'Features: +server -lua'\n")
    with pytest.raises(PandocNotFound) as caught:
        word.find_pandoc(lambda _: no_lua)
    assert caught.value.details["reason"] == "no_lua"
    monkeypatch.setattr(Path, "is_file", lambda _: False)
    with pytest.raises(PandocNotFound) as caught:
        word.find_pandoc(lambda _: None)
    assert caught.value.details["reason"] == "missing"


def test_csl_items_only_cited_citable_without_private_fields() -> None:
    entries = [
        LibraryEntry(citekey="zh", verified=True, retracted=False, csl={"id": "other", "title": "中文研究", "abstract": "secret", "note": "private", "custom": {"x": 1}}),
        LibraryEntry(citekey="ja", verified=True, retracted=False, csl={"title": "これはテストです"}),
        LibraryEntry(citekey="en", verified=True, retracted=False, csl={"title": "English title", "language": "en-GB"}),
        LibraryEntry(citekey="raw", verified=False, retracted=False, csl={"title": "Not citable"}),
    ]
    items = word.csl_items(entries, ["zh", "ja", "en", "raw"])
    assert [item["id"] for item in items] == ["zh", "ja", "en"]
    assert items[0]["language"] == "zh-CN"
    assert items[1]["language"] == "ja"
    assert items[2]["language"] == "en-GB"
    assert not {"abstract", "note", "custom"} & set(items[0])


def test_resolve_csl_and_reference_doc(tmp_path: Path) -> None:
    assert word.resolve_csl(None, "zh-CN").id == "gb7714-2015-numeric"
    assert word.resolve_csl(None, "en").id == "chicago-author-date"
    assert word.resolve_csl("gb7714-2015-author-date", "en").path.is_file()
    valid = tmp_path / "custom.csl"
    valid.write_text('<?xml version="1.0"?><style xmlns="http://purl.org/net/xbiblio/csl"><info/></style>', encoding="utf-8")
    assert word.resolve_csl(str(valid), "en").id == "custom"
    dependent = tmp_path / "dependent.csl"
    dependent.write_text('<style xmlns="http://purl.org/net/xbiblio/csl"><info><link rel="independent-parent" href="https://example.org/parent"/></info></style>', encoding="utf-8")
    with pytest.raises(WordOptionInvalid) as caught:
        word.resolve_csl(str(dependent), "en")
    assert caught.value.details["reason"] == "dependent_style"
    assert caught.value.details["parent"] == "https://example.org/parent"
    with pytest.raises(WordOptionInvalid) as caught:
        word.resolve_csl("relative.csl", "en")
    assert caught.value.details["reason"] == "not_absolute"
    linked = tmp_path / "linked.csl"
    linked.symlink_to(valid)
    with pytest.raises(WordOptionInvalid) as caught:
        word.resolve_csl(str(linked), "en")
    assert caught.value.details["reason"] == "link"
    doctype = tmp_path / "doctype.csl"
    doctype.write_text('<!DOCTYPE style><style xmlns="http://purl.org/net/xbiblio/csl"/>', encoding="utf-8")
    with pytest.raises(WordOptionInvalid) as caught:
        word.resolve_csl(str(doctype), "en")
    assert caught.value.details["reason"] == "doctype"
    reference = make_docx([])
    path = tmp_path / "reference.docx"
    path.write_bytes(reference)
    assert word.read_reference_doc(str(path)) == reference
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"junk")
    with pytest.raises(WordOptionInvalid) as caught:
        word.read_reference_doc(str(bad))
    assert caught.value.details["field"] == "reference_doc"
    assert caught.value.details["reason"] == "not_docx"


@pytest.mark.parametrize(
    ("option", "name", "content", "reason"),
    [
        ("csl", "gone.csl", None, "missing"),
        ("csl", "big.csl", b"x" * (1024 * 1024 + 1), "too_large"),
        ("reference_doc", "gone.docx", None, "missing"),
        ("reference_doc", "big.docx", b"x" * (20 * 1024 * 1024 + 1), "too_large"),
        ("reference_doc", "macro.docx", "macro", "macro"),
    ],
)
def test_option_file_refusals(tmp_path: Path, option: str, name: str, content: object, reason: str) -> None:
    path = tmp_path / name
    if content == "macro":
        path.write_bytes(make_docx([]))
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("word/vbaProject.bin", b"macro")
    elif isinstance(content, bytes):
        path.write_bytes(content)
    with pytest.raises(WordOptionInvalid) as caught:
        word.resolve_csl(str(path), "en") if option == "csl" else word.read_reference_doc(str(path))
    assert caught.value.details["field"] == option
    assert caught.value.details["reason"] == reason


def test_failed_sips_conversion_is_not_also_low_resolution(tmp_path: Path) -> None:
    prepared = make_prepared(tmp_path, "\\includegraphics{figures/c.pdf}\n")
    prepared.figure_data["figures/c.pdf"] = b"%PDF-1.4\n"
    source = flatten(prepared)

    def failed(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1)

    word.prepare_figures(source, prepared, tmp_path, failed, which=lambda n: "/usr/bin/sips" if n == "sips" else None)
    assert [issue.code for issue in source.issues] == ["figure_not_converted"]


def test_timeout_kills_the_children_of_pandoc(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    executable = program(tmp_path / "pandoc", f"#!/bin/sh\nsleep 30 &\necho $! > '{pid_file}'\nwait\n")
    info = word.PandocInfo(executable, (3, 9), "3.9", True)
    run = word.run_pandoc(info, tmp_path, timeout_s=1, source_date_epoch=0, cited=False, csl=False, bundled_csl=False, language="en")
    assert run.timed_out
    child = int(pid_file.read_text())
    for _ in range(50):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            break
        time.sleep(0.1)
    assert not state or state.startswith("Z")


def test_read_log_codes_deduplication_layout_and_line_map() -> None:
    source = WordSource("First line\n\\badcmd{x}\n\\unknownmath{x}\n", [("papers/W0001/sections/main.tex", 1), ("papers/W0001/sections/main.tex", 2), ("papers/W0001/sections/main.tex", 3)], [], [], {})
    messages = [
        {"type": "SkippedContent", "verbosity": "INFO", "contents": "\\centering", "line": 1, "column": 2},
        {"type": "SkippedContent", "verbosity": "INFO", "contents": "\\hline", "line": 1, "column": 3},
        {"type": "SkippedContent", "verbosity": "INFO", "contents": "\\badcmd{x}", "line": 2, "column": 1},
        {"type": "SkippedContent", "verbosity": "INFO", "contents": "\\badcmd{x}", "line": 2, "column": 1},
        {"type": "CouldNotConvertTeXMath", "verbosity": "WARNING", "contents": "\\unknownmath{x}"},
        {"type": "CouldNotFetchResource", "verbosity": "WARNING", "path": "fig-1.pdf", "message": "not found"},
        {"type": "NoTranslation", "verbosity": "WARNING", "pretty": "The term Figure has no translation defined."},
    ]
    issues, layout = word.read_log(json.dumps(messages), source)
    assert layout == 2
    assert [issue.code for issue in issues] == ["command_skipped", "math_as_tex", "figure_not_converted", "pandoc_message"]
    assert issues[0].file == "papers/W0001/sections/main.tex"
    assert issues[0].line == 2
    assert issues[1].line == 3
    assert issues[1].detail == "\\unknownmath{x}"


def prepared_with_figures(tmp_path: Path):
    prepared = make_prepared(tmp_path, "\\includegraphics{figures/a.png}\n\\includegraphics{figures/b.jpg}\n\\includegraphics{figures/c.pdf}\n")
    prepared.figure_data.update({"figures/a.png": b"\x89PNG\r\n\x1a\nimage", "figures/b.jpg": b"\xff\xd8\xffimage", "figures/c.pdf": b"%PDF-1.4\nfake"})
    return prepared


def test_prepare_figures_png_jpeg_pdf_and_missing_converter(tmp_path: Path) -> None:
    prepared = prepared_with_figures(tmp_path)
    source = flatten(prepared)

    def convert(argv, **kwargs):
        output = kwargs["cwd"] / (argv[-1] + ".png")
        output.write_bytes(b"\x89PNG\r\n\x1a\nconverted")
        return subprocess.CompletedProcess(argv, 0)

    used = word.prepare_figures(source, prepared, tmp_path, convert, which=lambda name: "/fake/pdftocairo" if name == "pdftocairo" else None)
    assert used == "pdftocairo"
    assert (tmp_path / "fig-1.png").is_file()
    assert (tmp_path / "fig-2.jpg").is_file()
    assert (tmp_path / "fig-3.png").is_file()
    assert not source.issues

    second = flatten(prepared)
    used = word.prepare_figures(second, prepared, tmp_path, which=lambda _: None)
    assert used is None
    assert "figures/c.pdf" in second.tex
    assert "fig-3.png" not in second.tex
    issue = next(issue for issue in second.issues if issue.code == "figure_not_converted")
    assert issue.token == "figures/c.pdf"
    assert issue.detail == "pdftocairo, pdftoppm, gs, sips"
    assert issue.file == "papers/W0001/sections/main.tex"
    assert issue.line == 3


def test_prepare_figures_sips_warns_about_resolution(tmp_path: Path) -> None:
    prepared = make_prepared(tmp_path, "\\includegraphics{figures/c.pdf}\n")
    prepared.figure_data["figures/c.pdf"] = b"%PDF-1.4\n"
    source = flatten(prepared)

    def convert(argv, **kwargs):
        Path(argv[-1]).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(argv, 0)

    assert word.prepare_figures(source, prepared, tmp_path, convert, which=lambda name: "/usr/bin/sips" if name == "sips" else None) == "sips"
    assert [issue.code for issue in source.issues] == ["figure_low_resolution"]


def fake_pandoc(path: Path, log: Path, behavior: str) -> word.PandocInfo:
    body = f"""#!{sys.executable}
import json, os, pathlib, sys, time, zipfile
behavior = {behavior!r}
log = pathlib.Path({str(log)!r})
log.write_text(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "mode": oct(os.stat(os.getcwd()).st_mode & 0o777), "secret": os.environ.get('ORANGE_TEST_SECRET'), "epoch": os.environ.get('SOURCE_DATE_EPOCH'), "data": os.listdir(pathlib.Path('data'))}}))
if behavior == 'hang':
    time.sleep(30)
if behavior == 'fail':
    sys.stderr.write('failed in ' + os.getcwd())
    raise SystemExit(7)
if behavior == 'junk':
    pathlib.Path('out.docx').write_bytes(b'junk')
    raise SystemExit(0)
paragraphs = ''.join('<w:p><w:r><w:t>' + text + '</w:t></w:r></w:p>' for text in ('A test paper', 'Ada Lovelace', 'A short sentence.'))
document = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + paragraphs + '</w:body></w:document>'
with zipfile.ZipFile('out.docx', 'w') as z:
    z.writestr('word/document.xml', document)
    z.writestr('word/styles.xml', '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
    z.writestr('pandoc-log.json', '[]')
"""
    executable = program(path, body)
    return word.PandocInfo(executable, (3, 9, 0, 2), "3.9.0.2", True)


def test_export_runs_sandboxed_with_clean_environment_and_removes_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "record.json"
    info = fake_pandoc(tmp_path / "pandoc", log, "ok")
    monkeypatch.setattr(word, "_default_reference", lambda *_: make_docx([]))
    monkeypatch.setenv("ORANGE_TEST_SECRET", "must-not-pass")
    prepared = make_prepared(tmp_path, "A short sentence.")
    result, data = word.export(prepared, pandoc=info, timeout_s=5)
    assert result.ok is True
    assert data is not None
    record = json.loads(log.read_text())
    assert "--sandbox" in record["argv"]
    assert record["secret"] is None
    assert record["epoch"] == str(prepared.source_date_epoch)
    assert record["data"] == []
    assert record["mode"] == "0o700"
    assert not Path(record["cwd"]).exists()
    assert result.sha256
    assert result.bytes == len(data)
    assert not [warning for warning in result.warnings if warning.code == "text_missing"]


@pytest.mark.parametrize("behavior", ["hang", "fail", "junk"])
def test_export_failures_remove_temp_and_return_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behavior: str) -> None:
    log = tmp_path / f"{behavior}.json"
    info = fake_pandoc(tmp_path / behavior, log, behavior)
    monkeypatch.setattr(word, "_default_reference", lambda *_: make_docx([]))
    prepared = make_prepared(tmp_path, "A short sentence.")
    result, data = word.export(prepared, pandoc=info, timeout_s=0.2 if behavior == "hang" else 5)
    assert result.ok is False
    assert data is None
    assert result.errors[0].code == {"hang": "timeout", "fail": "pandoc_failed", "junk": "output_invalid"}[behavior]
    record = json.loads(log.read_text())
    assert not Path(record["cwd"]).exists()
    if behavior == "fail":
        assert record["cwd"] not in (result.errors[0].message or "")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this system")
def test_a_fifo_as_style_file_is_refused_at_once(tmp_path: Path) -> None:
    fifo = tmp_path / "style.csl"
    os.mkfifo(fifo)
    caught: list[WordOptionInvalid] = []

    def run() -> None:
        try:
            word.resolve_csl(str(fifo), "en")
        except WordOptionInvalid as exc:
            caught.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert caught[0].details["reason"] == "not_a_file"


def test_equal_formulas_are_placed_in_order() -> None:
    tex = "$x = y$\ntext\n$x\n= y$\n"
    source = WordSource(tex=tex, line_map=[("s.tex", n) for n in range(1, 5)], figures=[], issues=[], counts={})
    item = {"type": "CouldNotConvertTeXMath", "verbosity": "WARNING", "contents": "x = y"}
    issues, _ = word.read_log(json.dumps([item, item]), source)
    assert [(issue.file, issue.line) for issue in issues] == [("s.tex", 1), ("s.tex", 3)]


def test_a_picture_missing_from_the_document_is_reported_with_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = fake_pandoc(tmp_path / "pandoc", tmp_path / "record.json", "ok")  # its document has no picture
    monkeypatch.setattr(word, "_default_reference", lambda *_: make_docx([]))
    prepared = make_prepared(tmp_path, "A short sentence.\n\\includegraphics{figures/a.png}\n")
    prepared.figure_data["figures/a.png"] = b"\x89PNG\r\n\x1a\nimage"
    result, _ = word.export(prepared, pandoc=info, timeout_s=5)
    found = [w for w in result.warnings if w.code == "figure_missing"]
    assert [(w.token, w.file, w.line) for w in found] == [("figures/a.png", "papers/W0001/sections/main.tex", 2)]


@pytest.mark.parametrize(
    ("contents", "content"),
    [
        ("\\noindent{Kept words}", True),
        ("\\centering{\\includegraphics{fig-1.png}}", True),
        ("\\medskip\\begin{tabular}{l}a\\end{tabular}", True),
        ("\\vspace{2pt}", False),
        ("\\setlength{\\tabcolsep}{3pt}", False),
        ("\\noindent", False),
    ],
)
def test_a_skipped_layout_command_with_content_is_reported(contents: str, content: bool) -> None:
    message = {"type": "SkippedContent", "verbosity": "INFO", "contents": contents, "line": 1, "column": 1}
    issues, layout = word.read_log(json.dumps([message]))
    assert ([i.code for i in issues], layout) == ((["command_skipped"], 0) if content else ([], 1))
