"""Knowledge-base ingestion decodes CID-keyed fonts without ``/ToUnicode`` as the review stage does
(``orange_core.pdftext.fonts``; ``orange_core.kb.ingest`` module docstring).

XeLaTeX + ctex with the Fandol fonts (ctex's default on Linux / WSL) writes Type 0 fonts of Adobe-GB1-5
with ``Identity-H`` and no ``/ToUnicode``: pypdf alone returns garbage code points (some of them digits),
which used to be chunked, embedded and retrieved. The crafted PDFs need no font program (pypdf does not
read one to extract text); ``tests/papers/data/xdvipdfmx-20250410-fandol.pdf`` is a real build of the CI
``tex`` job."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.kb.ingest import (
    PDF_TEXT_VERSION,
    _fold_pdf_lines,
    extract_pdf_pages,
    ingest_file,
    load_source,
    pdf_text_changed,
    read_pdf,
    sanitize_text,
)
from orange_core.kb.model import KbLayer, KbProblem, KbProblemCode, MediaType
from orange_core.kb.retriever import LanceRetriever, SourceFile, SyncReport
from orange_core.kb.service import RefreshReport
from orange_core.pdftext.cidmaps import cid_map
from orange_core.pdftext.fonts import CidFonts
from orange_core.pdftext.visible import extract_visible_text
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

FANDOL_PDF = Path(__file__).resolve().parents[1] / "papers" / "data" / "xdvipdfmx-20250410-fandol.pdf"


def _cids(text: str, collection: str = "Adobe-GB1") -> bytes:
    """``text`` as the two-byte CIDs of ``collection`` (the lowest CID of each character)."""
    table = cid_map(collection)
    assert table is not None
    first: dict[str, int] = {}
    for cid, value in table.items():
        first.setdefault(value, cid)
    return b"".join(first[ch].to_bytes(2, "big") for ch in text)


def _show(data: bytes, *, font: str = "/F2", y: int = 700) -> bytes:
    return b"BT %s 12 Tf 72 %d Td <%s> Tj ET\n" % (font.encode(), y, data.hex().encode())


def _stream(data: bytes) -> DecodedStreamObject:
    stream = DecodedStreamObject()
    stream.set_data(data)
    return stream


class _Doc:
    """A PDF with a Helvetica font and Type 0 fonts without a font program."""

    def __init__(self) -> None:
        self.w = PdfWriter()
        self.helvetica = self.w._add_object(
            DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
        )

    def cid_font(
        self,
        *,
        ordering: str = "GB1",
        supplement: int = 5,
        name: str = "FandolSong-Regular",
        to_unicode: dict[int, str] | None = None,
    ) -> object:
        descendant = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/CIDFontType0"),
                NameObject("/BaseFont"): NameObject(f"/ABCDEF+{name}"),
                NameObject("/CIDSystemInfo"): DictionaryObject(
                    {
                        NameObject("/Registry"): TextStringObject("Adobe"),
                        NameObject("/Ordering"): TextStringObject(ordering),
                        NameObject("/Supplement"): NumberObject(supplement),
                    }
                ),
                NameObject("/DW"): NumberObject(1000),
            }
        )
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type0"),
                NameObject("/BaseFont"): NameObject(f"/ABCDEF+{name}-Identity-H"),
                NameObject("/Encoding"): NameObject("/Identity-H"),
                NameObject("/DescendantFonts"): ArrayObject([self.w._add_object(descendant)]),
            }
        )
        if to_unicode is not None:
            lines = [b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /T def",
                     b"1 begincodespacerange <0000> <FFFF> endcodespacerange", b"%d beginbfchar" % len(to_unicode)]  # fmt: skip
            lines += [
                b"<%04X> <%s>" % (code, t.encode("utf-16-be").hex().encode())
                for code, t in to_unicode.items()
            ]
            lines += [b"endbfchar endcmap CMapName currentdict /CMap defineresource pop end end"]
            font[NameObject("/ToUnicode")] = self.w._add_object(_stream(b"\n".join(lines)))
        return self.w._add_object(font)

    def page(
        self, content: bytes, fonts: dict[str, object], xobjects: dict[str, object] | None = None
    ) -> None:
        page = self.w.add_blank_page(width=612, height=792)
        resources = {NameObject("/Font"): DictionaryObject({NameObject(k): v for k, v in fonts.items()})}
        if xobjects:
            resources[NameObject("/XObject")] = DictionaryObject(
                {NameObject(k): v for k, v in xobjects.items()}
            )
        page[NameObject("/Resources")] = DictionaryObject(resources)
        page[NameObject("/Contents")] = self.w._add_object(_stream(content))

    def form(self, content: bytes, fonts: dict[str, object]) -> object:
        form = _stream(content)
        form.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): ArrayObject(
                    [NumberObject(0), NumberObject(0), NumberObject(612), NumberObject(792)]
                ),
                NameObject("/Resources"): DictionaryObject(
                    {NameObject("/Font"): DictionaryObject({NameObject(k): v for k, v in fonts.items()})}
                ),
            }
        )
        return self.w._add_object(form)

    def save(self, path: Path) -> Path:
        buf = io.BytesIO()
        self.w.write(buf)
        path.write_bytes(buf.getvalue())
        return path


def _pypdf_alone(path: Path) -> list[str]:
    """What kb ingestion extracted before CID fonts were decoded (pypdf alone)."""
    return [_fold_pdf_lines(sanitize_text(p.extract_text() or "")) for p in PdfReader(path).pages]


# ============================================================================================
# the Fandol build of the CI tex job
# ============================================================================================


def test_a_fandol_pdf_is_ingested_as_its_chinese_text() -> None:
    assert "参考" not in "".join(_pypdf_alone(FANDOL_PDF))  # pypdf alone: garbage
    sha = hashlib.sha256(FANDOL_PDF.read_bytes()).hexdigest()
    document, chunks = ingest_file(FANDOL_PDF, layer=KbLayer.PROJECT, relpath="zh.pdf", content_sha256=sha)
    assert document.media_type is MediaType.PDF and document.pages == 2 and document.undecodable == []
    assert document.text.startswith(
        "图预训练在分子性质预测中的迁移效果 Eval Author 摘要 [DEMO] 本节说明摘要。"
    )
    assert "关键词：图神经网络；迁移学习" in document.text
    # the real numbers, no garbage digits
    assert "[DEMO] 证据账本中记录的结果为 31.5, 29.75。" in document.text
    assert "�" not in document.text
    joined = "".join(c.text for c in chunks)
    assert "本节建立在已核验的工作之上 [1-2] 。" in joined and "4 实验" in joined
    assert chunks[0].page_start == 1


def test_kb_reads_the_fandol_pdf_as_the_review_stage_does() -> None:
    """The same decoding as the visible text (nothing is hidden in this PDF): only kb's line folding differs."""
    visible = extract_visible_text(FANDOL_PDF)
    assert not visible.report.stripped and visible.report.undecodable == []
    assert read_pdf(FANDOL_PDF).pages == [_fold_pdf_lines(page) for page in visible.pages]


# ============================================================================================
# crafted PDFs
# ============================================================================================


def test_adobe_gb1_without_to_unicode_is_decoded_and_latin_text_stays(tmp_path: Path) -> None:
    doc = _Doc()
    gb1 = doc.cid_font()
    doc.page(_show(_cids("参考文献")) + _show(_cids("测试 95.3"), y=680) + b"BT /F1 12 Tf 72 660 Td (Latin text) Tj ET",
             {"/F1": doc.helvetica, "/F2": gb1})  # fmt: skip
    path = doc.save(tmp_path / "gb1.pdf")
    assert "参考文献" not in _pypdf_alone(path)[0]
    pdf = read_pdf(path)
    assert pdf.pages == ["参考文献测试 95.3 Latin text"] and pdf.undecodable == []
    assert extract_pdf_pages(path) == (pdf.pages, "")


def test_undecodable_glyphs_are_u_fffd_and_reported_with_their_pages(tmp_path: Path) -> None:
    """Adobe-Identity (CIDs are glyph numbers): pypdf alone reads 0x0039 as "9" and 0x0ED3 as a Lao digit;
    the index gets U+FFFD instead and the source is reported as partly unreadable."""
    doc = _Doc()
    identity = doc.cid_font(ordering="Identity", supplement=0, name="SomeFont")
    doc.page(b"BT /F1 12 Tf 72 700 Td (Readable page) Tj ET", {"/F1": doc.helvetica})
    doc.page(_show(bytes.fromhex("00390ED30035")) + b"BT /F1 12 Tf 72 660 Td (Readable) Tj ET",
             {"/F1": doc.helvetica, "/F2": identity})  # fmt: skip
    path = doc.save(tmp_path / "identity.pdf")
    assert any(ch.isdigit() for ch in _pypdf_alone(path)[1])
    source = load_source(path)
    assert source.pages == ["Readable page", "��� Readable"]
    [font] = source.undecodable
    assert (font.font, font.reason, font.collection, font.encoding, font.glyphs, font.pages) == (
        "SomeFont-Identity-H",
        "unknown_collection",
        "Adobe-Identity-0",
        "Identity-H",
        3,
        [2],
    )
    document, _chunks = ingest_file(path, layer=KbLayer.USER, relpath="identity.pdf", content_sha256="x")
    assert document.undecodable == source.undecodable


def test_codes_pypdf_reads_as_one_character_never_show_its_guess(tmp_path: Path) -> None:
    """0xD835 followed by 0xDFD7 is U+1D7D7 MATHEMATICAL DIGIT NINE to pypdf: two U+FFFD instead."""
    doc = _Doc()
    doc.page(_show(bytes.fromhex("D835DFD70041")), {"/F2": doc.cid_font(ordering="Identity", supplement=0)})
    path = doc.save(tmp_path / "pair.pdf")
    assert "\U0001d7d7" in _pypdf_alone(path)[0]
    pdf = read_pdf(path)
    assert pdf.pages == ["�" * 3] and pdf.undecodable[0].glyphs == 3


def test_cids_beyond_the_collection_are_reported_as_unmapped(tmp_path: Path) -> None:
    doc = _Doc()
    doc.page(_show(_cids("参") + (40000).to_bytes(2, "big")), {"/F2": doc.cid_font()})
    pdf = read_pdf(doc.save(tmp_path / "unmapped.pdf"))
    assert pdf.pages == ["参�"]
    [font] = pdf.undecodable
    assert (font.reason, font.glyphs, font.collection) == ("unmapped_cid", 1, "Adobe-GB1-5")


def test_a_font_s_own_to_unicode_is_used_as_it_is(tmp_path: Path) -> None:
    codes = _cids("参考")
    own = {int.from_bytes(codes[:2], "big"): "A", int.from_bytes(codes[2:], "big"): "B"}
    doc = _Doc()
    doc.page(_show(codes), {"/F2": doc.cid_font(to_unicode=own)})
    path = doc.save(tmp_path / "own.pdf")
    assert CidFonts.of(PdfReader(path), 1) is None  # nothing to do: the PDF is not touched
    assert read_pdf(path).pages == ["AB"] == _pypdf_alone(path)


def test_fonts_shared_by_pages_and_forms_decode_everywhere(tmp_path: Path) -> None:
    """One font on two pages and in a form page 2 paints twice; ``q`` / ``Q`` restore the font, a
    ``TJ`` array, ``'`` and ``"`` show text too: every code pypdf reads is in the page's map."""
    doc = _Doc()
    gb1 = doc.cid_font()
    form = doc.form(_show(_cids("表格"), font="/G"), {"/G": gb1})
    page2 = (
        b"BT /F2 12 Tf 72 700 Td [<" + _cids("第二").hex().encode() + b"> -200 <" + _cids("页").hex().encode()
        + b">] TJ ET\nq BT /F1 12 Tf 72 680 Td (Latin) Tj ET Q\n"
        + b"q BT /F2 12 Tf 72 660 Td 14 TL <" + _cids("引号").hex().encode() + b"> ' 0 0 <"
        + _cids("双引").hex().encode() + b"> \" ET Q\n"
        + b"q 1 0 0 1 0 -200 cm /Fm Do Q q 1 0 0 1 0 -300 cm /Fm Do Q"
    )  # fmt: skip
    doc.page(_show(_cids("第一页")), {"/F2": gb1})
    doc.page(page2, {"/F1": doc.helvetica, "/F2": gb1}, {"/Fm": form})
    pdf = read_pdf(doc.save(tmp_path / "shared.pdf"))
    assert pdf.pages[0] == "第一页"
    assert "".join(pdf.pages[1].split()) == "第二页Latin引号双引表格表格"
    assert pdf.undecodable == []


def test_a_form_painted_twice_counts_its_undecodable_glyphs_twice(tmp_path: Path) -> None:
    doc = _Doc()
    identity = doc.cid_font(ordering="Identity", supplement=0, name="FigureFont")
    form = doc.form(_show(bytes.fromhex("00410042"), font="/G"), {"/G": identity})
    doc.page(b"/Fm Do /Fm Do", {}, {"/Fm": form})
    pdf = read_pdf(doc.save(tmp_path / "figure.pdf"))
    assert pdf.pages == ["�� ��"]
    [font] = pdf.undecodable
    assert (font.font, font.glyphs, font.pages) == ("FigureFont-Identity-H", 4, [1])


def test_resources_inherited_from_the_page_tree_are_decoded(tmp_path: Path) -> None:
    """A page whose fonts are in the resources of the page tree (pypdf reads them there too)."""
    doc = _Doc()
    doc.page(_show(_cids("继承的资源")), {"/F2": doc.cid_font()})
    page = doc.w.pages[0]
    resources = page[NameObject("/Resources")]
    del page[NameObject("/Resources")]
    doc.w._root_object["/Pages"].get_object()[NameObject("/Resources")] = resources
    path = doc.save(tmp_path / "inherited.pdf")
    tree = PdfReader(path).trailer["/Root"]["/Pages"]  # before the reader flattens the page tree
    assert "/Resources" in tree and "/Resources" not in tree["/Kids"][0].get_object()
    assert read_pdf(path).pages == ["继承的资源"]


def test_a_page_pypdf_cannot_extract_is_empty_and_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _Doc()
    identity = doc.cid_font(ordering="Identity", supplement=0)
    doc.page(_show(bytes.fromhex("0041")), {"/F2": identity})
    doc.page(_show(bytes.fromhex("00410042")), {"/F2": identity})
    path = doc.save(tmp_path / "broken-page.pdf")
    from pypdf import PageObject

    real = PageObject.extract_text
    calls = iter(range(10))

    def flaky(self: PageObject, *args: object, **kwargs: object) -> str:
        if next(calls) == 0:
            raise ValueError("broken page")
        return real(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(PageObject, "extract_text", flaky)
    pdf = read_pdf(path)
    assert pdf.pages == ["", "��"]
    # the report comes from the visible-text interpreter's glyph scan, which reads page 1's content
    # stream even though pypdf could not extract its text
    assert [(f.glyphs, f.pages) for f in pdf.undecodable] == [(3, [1, 2])]


# ============================================================================================
# PDFs that already decode are read by pypdf untouched
# ============================================================================================


@pytest.mark.parametrize(
    ("pages", "title"),
    [
        ([["A single line of text."]], None),
        (
            [["First page with a hyphen-", "ated word and a line", "folded into it."], ["Second page."]],
            "A Title",
        ),
        ([["Equations: E = mc^2, 1.5e-3 and (brackets) \\ backslash"], [], ["after an empty page"]], None),
    ],
)
def test_pdfs_without_cid_fonts_give_the_same_text_as_before(
    tmp_path: Path, make_pdf: Callable[..., bytes], pages: list[list[str]], title: str | None
) -> None:
    """The kb fixtures (``conftest.build_pdf``): byte-identical to pypdf alone, and nothing is touched."""
    path = tmp_path / "plain.pdf"
    path.write_bytes(make_pdf(pages, title=title))
    assert CidFonts.of(PdfReader(path), len(pages)) is None
    pdf = read_pdf(path)
    assert pdf.pages == _pypdf_alone(path) and pdf.undecodable == []
    assert all(
        p.encode("utf-8") == q.encode("utf-8") for p, q in zip(pdf.pages, _pypdf_alone(path), strict=True)
    )
    # indexed before the visible text: read again once (it may have carried hidden text)
    assert pdf_text_changed(path, None) and pdf_text_changed(path, "cid-1")
    assert not pdf_text_changed(path, PDF_TEXT_VERSION)


def test_an_encoding_pypdf_decodes_is_left_to_it(tmp_path: Path) -> None:
    doc = _Doc()
    font = doc.cid_font()
    font.get_object()[NameObject("/Encoding")] = NameObject("/UniGB-UTF16-H")  # type: ignore[attr-defined]
    doc.page(_show("中文".encode("utf-16-be")), {"/F2": font})
    path = doc.save(tmp_path / "utf16.pdf")
    assert read_pdf(path).pages == ["中文"] == _pypdf_alone(path)
    assert not pdf_text_changed(path, PDF_TEXT_VERSION)


# ============================================================================================
# the index
# ============================================================================================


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


def _identity_pdf(path: Path) -> Path:
    doc = _Doc()
    identity = doc.cid_font(ordering="Identity", supplement=0, name="SomeFont")
    doc.page(b"BT /F1 12 Tf 72 700 Td (Readable turbulence notes) Tj ET", {"/F1": doc.helvetica})
    doc.page(_show(bytes.fromhex("00390ED3")), {"/F2": identity})
    doc.page(_show(bytes.fromhex("0035")), {"/F2": identity})
    return doc.save(path)


async def test_the_index_finds_fandol_text_and_reports_partly_unreadable_pdfs(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "zh.pdf").write_bytes(FANDOL_PDF.read_bytes())
    _identity_pdf(root / "identity.pdf")
    (root / "notes.md").write_text("# Notes\n\nPlain notes.\n", encoding="utf-8")
    r = LanceRetriever(tmp_path / "db", KbLayer.PROJECT, root, fts_backend="python")
    report = await r.sync(_sources(root))
    assert sorted(report.added) == ["identity.pdf", "notes.md", "zh.pdf"] and report.failed == {}
    assert list(report.partly_unreadable) == ["identity.pdf"]
    problem = report.partly_unreadable["identity.pdf"]
    assert problem.code is KbProblemCode.PARTLY_UNREADABLE
    assert problem.args == {"glyphs": 3, "pages": "2–3", "fonts": "SomeFont-Identity-H"}
    assert problem.localized("en") == (
        "Orange could not read the text of 3 glyphs in identity.pdf (page(s) 2–3; font(s): SomeFont-Identity-H): "
        "the PDF gives no Unicode for them that Orange can use. They are indexed as “�”, so searches cannot "
        "find what those places say; read those pages in the PDF."
    )
    assert problem.localized("zh-CN").startswith(
        "Orange 读不出 identity.pdf 中 3 个字形的文字（第 2–3 页；字体：SomeFont-Identity-H）"
    )

    hits = await r.search("迁移效果 分子性质预测", k=3)
    assert hits and hits[0].doc_id == "project:zh.pdf" and "图预训练" in hits[0].text
    assert (await r.search("turbulence", k=1))[0].doc_id == "project:identity.pdf"

    meta = r.read_meta()
    assert meta is not None
    assert [f.glyphs for f in meta.docs["identity.pdf"].undecodable] == [3]
    assert meta.docs["zh.pdf"].undecodable == []
    assert {rel: d.pdf_text for rel, d in meta.docs.items()} == {
        "identity.pdf": PDF_TEXT_VERSION,
        "zh.pdf": PDF_TEXT_VERSION,
        "notes.md": None,
    }
    assert r.status().partly_unreadable == 1 and r.status().failed == 0
    again = await r.sync(_sources(root))
    assert not again.changed and again.unchanged == 3 and again.partly_unreadable == {}


@pytest.mark.parametrize("older", [None, "cid-1"])
async def test_pdfs_indexed_before_the_visible_text_are_read_again_once(
    tmp_path: Path, make_pdf: Callable[..., bytes], older: str | None
) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "zh.pdf").write_bytes(FANDOL_PDF.read_bytes())
    (root / "en.pdf").write_bytes(make_pdf([["Finite element meshes."]]))
    r = LanceRetriever(tmp_path / "db", KbLayer.PROJECT, root, fts_backend="python")
    await r.sync(_sources(root))
    meta = r.read_meta()
    assert meta is not None
    for doc in meta.docs.values():  # an index written by an older version (None: before versions)
        doc.pdf_text = older
    r._write_meta(meta)

    report = await r.sync(_sources(root))
    # every PDF indexed before the visible text may carry hidden text: all are read again, once
    assert report.updated == ["en.pdf", "zh.pdf"] and report.unchanged == 0
    assert report.added == report.removed == []
    meta = r.read_meta()
    assert meta is not None and {d.pdf_text for d in meta.docs.values()} == {PDF_TEXT_VERSION}
    assert (await r.search("迁移效果", k=1))[0].doc_id == "project:zh.pdf"
    assert not (await r.sync(_sources(root))).changed
    assert pdf_text_changed(root / "zh.pdf", None) and not pdf_text_changed(root / "zh.pdf", PDF_TEXT_VERSION)


def test_the_refresh_report_lists_partly_unreadable_files_after_failures() -> None:
    failed = KbProblem(code=KbProblemCode.INGEST_FAILED, path="broken.pdf", args={"reason": "invalid_pdf"})
    partly = KbProblem(
        code=KbProblemCode.PARTLY_UNREADABLE, path="x.pdf", args={"glyphs": 1, "pages": "4", "fonts": "F"}
    )
    layer = SyncReport(layer=KbLayer.USER, failed={"broken.pdf": failed}, partly_unreadable={"x.pdf": partly})
    report = RefreshReport(layers=[layer])
    assert report.all_problems() == [failed, partly]
    assert report.localized_problems("en")[1].startswith(
        "Orange could not read the text of 1 glyph in x.pdf (page(s) 4;"
    )
    assert report.totals()["failed"] == 1  # a partly unreadable file was indexed: not a failure
