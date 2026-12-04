"""Tier-1 PDF parsing in the knowledge base (plan D8; ``docs/dev/COMPONENTS.md``): a fake tier-1 parser
and a fake metadata source stand in for MinerU and GROBID (nothing is installed or run)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.components.pdf import BibHeader, Tier1Result
from orange_core.components.testing import fake_manager, write_install_record
from orange_core.config import AppConfig, ComponentsSection
from orange_core.kb.ingest import PDF_TEXT_VERSION, is_tier1_reader, load_source, read_pdf, read_pdf_best
from orange_core.kb.model import KbLayer
from orange_core.kb.retriever import LanceRetriever, SourceFile


class FakeTier1:
    def __init__(self, reader_id: str = "mineru-9.9.9", *, fail: bool = False, title: str = "") -> None:
        self.reader_id = reader_id
        self.fail = fail
        self.title = title
        self.calls: list[Path] = []

    def parse(self, path: Path) -> Tier1Result:
        self.calls.append(path)
        if self.fail:
            raise RuntimeError("tier 1 cannot read this file")
        return Tier1Result(
            pages=[f"![](images/logo.png)\n\n# Tier one: {path.stem}\n\n$$E = mc^2$$\n\nmesh​ refinement"],
            title=self.title,
        )


class FakeMetadata:
    source_id = "grobid-test"

    def __init__(self, title: str | None = "GROBID Title") -> None:
        self.title = title

    def header(self, path: Path) -> BibHeader | None:
        return BibHeader(title=self.title) if self.title is not None else None


class BrokenMetadata:
    source_id = "broken"

    def header(self, path: Path) -> BibHeader | None:
        raise RuntimeError("boom")


def _sources(root: Path) -> list[SourceFile]:
    return [
        SourceFile(
            relpath=p.relative_to(root).as_posix(),
            path=p,
            content_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in sorted(root.rglob("*"))
        if p.is_file()
    ]


def test_read_pdf_uses_tier1_and_sanitises(tmp_path: Path, make_pdf: Callable[..., bytes]) -> None:
    pdf = tmp_path / "shells.pdf"
    pdf.write_bytes(make_pdf([["Built-in text"]]))
    tier1 = FakeTier1()
    text = read_pdf(pdf, tier1=tier1)
    assert text.reader == "mineru-9.9.9" and text.tier1_failed is None
    assert "# Tier one: shells" in text.pages[0] and "$$E = mc^2$$" in text.pages[0]
    assert "​" not in text.pages[0]  # sanitised like any text
    assert text.title == "Tier one: shells"  # first Markdown heading (no PDF metadata title)
    assert is_tier1_reader(text.reader) and not is_tier1_reader(PDF_TEXT_VERSION)


def test_title_precedence(tmp_path: Path, make_pdf: Callable[..., bytes]) -> None:
    pdf = tmp_path / "shells.pdf"
    pdf.write_bytes(make_pdf([["Built-in text"]], title="Metadata Title"))
    assert read_pdf(pdf, tier1=FakeTier1()).title == "Metadata Title"
    assert read_pdf(pdf, tier1=FakeTier1(), metadata=FakeMetadata()).title == "GROBID Title"
    assert read_pdf(pdf, metadata=FakeMetadata()).title == "GROBID Title"  # with the built-in reader too
    assert read_pdf(pdf, tier1=FakeTier1(), metadata=FakeMetadata(None)).title == "Metadata Title"
    assert read_pdf(pdf, metadata=BrokenMetadata()).title == "Metadata Title"  # never fails the ingest
    plain = tmp_path / "plain.pdf"
    plain.write_bytes(make_pdf([["Built-in text"]]))
    assert read_pdf(plain, tier1=FakeTier1(title="Parser Title")).title == "Parser Title"
    assert load_source(plain, tier1=FakeTier1()).title == "Tier one: plain"


def test_tier1_failure_falls_back_to_the_builtin_reader(
    tmp_path: Path, make_pdf: Callable[..., bytes]
) -> None:
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(make_pdf([["Built-in text"]]))
    text = read_pdf(pdf, tier1=FakeTier1(fail=True))
    assert text.reader == PDF_TEXT_VERSION and text.tier1_failed == "mineru-9.9.9"
    assert "Built-in text" in text.pages[0]


def test_read_pdf_best_resolves_installed_components(
    tmp_path: Path, make_pdf: Callable[..., bytes], orange_home: Path
) -> None:
    from orange_core.components import set_default_manager

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(make_pdf([["Built-in text"]]))
    manager = fake_manager(orange_home)
    set_default_manager(manager)
    assert read_pdf_best(pdf, AppConfig()).reader == PDF_TEXT_VERSION  # nothing installed
    write_install_record(manager, "mineru")
    best = read_pdf_best(pdf, AppConfig())
    assert best.reader == "mineru-4.2.3" and best.pages == ["[fake tier 1] paper.pdf"]
    off = AppConfig(components=ComponentsSection(pdf_parser="pypdf"))
    assert read_pdf_best(pdf, off).reader == PDF_TEXT_VERSION


async def test_index_routes_pdfs_to_tier1_and_back(tmp_path: Path, make_pdf: Callable[..., bytes]) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "a.pdf").write_bytes(make_pdf([["Alpha built-in"]]))
    (root / "notes.md").write_text("# Notes\n\nplain\n", encoding="utf-8")
    db = tmp_path / "db"

    builtin = LanceRetriever(
        db, KbLayer.PROJECT, root, fts_backend="python", pdf_tier1=None, pdf_metadata=None
    )
    first = await builtin.sync(_sources(root))
    assert sorted(first.added) == ["a.pdf", "notes.md"]
    meta = builtin.read_meta()
    assert meta is not None and meta.docs["a.pdf"].pdf_text == PDF_TEXT_VERSION

    # MinerU is installed: the unchanged PDF is read again by tier 1, the Markdown file is not
    tier1 = FakeTier1()
    with_t1 = LanceRetriever(
        db, KbLayer.PROJECT, root, fts_backend="python", pdf_tier1=tier1, pdf_metadata=None
    )
    report = await with_t1.sync(_sources(root))
    assert report.updated == ["a.pdf"] and report.unchanged == 1
    meta = with_t1.read_meta()
    assert meta is not None and meta.docs["a.pdf"].pdf_text == "mineru-9.9.9"
    assert meta.docs["a.pdf"].title == "Tier one: a"
    hits = await with_t1.search("refinement", k=1)
    assert hits and hits[0].doc_id == "project:a.pdf"
    assert not (await with_t1.sync(_sources(root))).changed
    assert len(tier1.calls) == 1

    # a newer tier-1 version reads it again
    newer = FakeTier1("mineru-10.0.0")
    r2 = LanceRetriever(db, KbLayer.PROJECT, root, fts_backend="python", pdf_tier1=newer, pdf_metadata=None)
    assert (await r2.sync(_sources(root))).updated == ["a.pdf"]

    # MinerU removed (or pdf_parser = "pypdf"): back to the built-in reader
    back = await builtin.sync(_sources(root))
    assert back.updated == ["a.pdf"]
    meta = builtin.read_meta()
    assert meta is not None and meta.docs["a.pdf"].pdf_text == PDF_TEXT_VERSION
    assert (await builtin.search("Alpha", k=1))[0].doc_id == "project:a.pdf"
    assert not (await builtin.sync(_sources(root))).changed


async def test_a_tier1_failure_is_not_retried_on_every_sync(
    tmp_path: Path, make_pdf: Callable[..., bytes]
) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "b.pdf").write_bytes(make_pdf([["Bravo built-in"]]))
    failing = FakeTier1(fail=True)
    r = LanceRetriever(
        tmp_path / "db", KbLayer.PROJECT, root, fts_backend="python", pdf_tier1=failing, pdf_metadata=None
    )
    first = await r.sync(_sources(root))
    assert first.added == ["b.pdf"] and first.failed == {}
    meta = r.read_meta()
    assert meta is not None
    assert (
        meta.docs["b.pdf"].pdf_text == PDF_TEXT_VERSION
        and meta.docs["b.pdf"].pdf_tier1_failed == "mineru-9.9.9"
    )
    again = await r.sync(_sources(root))
    assert not again.changed and again.unchanged == 1
    assert len(failing.calls) == 1
    # the file changes: tier 1 gets another chance
    (root / "b.pdf").write_bytes(make_pdf([["Bravo changed"]]))
    assert (await r.sync(_sources(root))).updated == ["b.pdf"]
    assert len(failing.calls) == 2
    # another tier-1 version gets another chance too
    fixed = FakeTier1("mineru-9.9.10")
    r2 = LanceRetriever(
        tmp_path / "db", KbLayer.PROJECT, root, fts_backend="python", pdf_tier1=fixed, pdf_metadata=None
    )
    assert (await r2.sync(_sources(root))).updated == ["b.pdf"]
    meta = r2.read_meta()
    assert meta is not None and meta.docs["b.pdf"].pdf_tier1_failed is None


async def test_auto_resolution_uses_the_settings(
    tmp_path: Path, make_pdf: Callable[..., bytes], orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.components import set_default_manager

    root = tmp_path / "src"
    root.mkdir()
    (root / "c.pdf").write_bytes(make_pdf([["Charlie built-in"]]))
    config = AppConfig()
    manager = fake_manager(orange_home, app_config=lambda: config)
    set_default_manager(manager)
    write_install_record(manager, "mineru")
    r = LanceRetriever(tmp_path / "db", KbLayer.PROJECT, root, fts_backend="python")  # "auto"
    await r.sync(_sources(root))
    meta = r.read_meta()
    assert meta is not None and meta.docs["c.pdf"].pdf_text == "mineru-4.2.3"
    config = AppConfig(components=ComponentsSection(pdf_parser="pypdf"))
    assert (await r.sync(_sources(root))).updated == ["c.pdf"]
    meta = r.read_meta()
    assert meta is not None and meta.docs["c.pdf"].pdf_text == PDF_TEXT_VERSION
