from __future__ import annotations

import time

import pytest
from orange_core.i18n import Translator
from orange_core.references.errors import ImportTooLarge, ImportTooMany, ImportUnreadable
from orange_core.references.import_parse import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ENTRIES,
    MAX_XML_DEPTH,
    ImportFormat,
    RawRecord,
    decode_bytes,
    detect_format,
    parse_file,
)
from orange_core.references.import_refs import DuplicateIndex, convert_records, preview_json


def _field_map(rec: RawRecord) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in rec.fields:
        out.setdefault(f.name, []).append(f.value)
    return out


SAMPLE_RIS = """TY  - JOUR
TI  - 构造样例：中文期刊测试
AU  - 张三
AU  - 李四
JA  - 缩写刊名
T2  - 构造样例学报
PY  - 2024
VL  - 12
IS  - 3
SP  - 10
EP  - 20
LA  - 中文
DO  - 10.5555/ris-jour-01
N1  - 私有笔记不应入库
L1  - file:///private/a.pdf
ER  -

TY  - THES
TI  - 构造样例：硕士学位论文
AU  - 张三
A2  - 导师甲
PB  - 样例大学
M3  - 硕士学位论文
PY  - 2023
LA  - 中文
ER  -

TY  - STAND
TI  - 构造样例：测试标准
AU  - 样例标准化委员会
M1  - GB/T 00000-2024
PB  - 样例出版社
PY  - 2024
ER  -
"""

SAMPLE_ENW = """%0 Journal Article
%T 构造样例：EndNote期刊测试
%A 张三
%A 李四
%J 构造样例学报
%D 2024
%V 12
%N 3
%P 10-20
%G 中文
%R 10.5555/enw-jour-01
%Z 笔记内容
%> internal-pdf://x.pdf

%0 Thesis
%T 构造样例：EndNote学位论文
%A 张三
%I 样例大学
%9 硕士学位论文
%D 2023

%0 Standard
%T 构造样例：EndNote标准
%A 样例委员会
%I 样例出版社
%D 2024
"""

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<xml><records>
<record>
  <ref-type name="Journal Article">17</ref-type>
  <titles>
    <title><style face="normal">构造样例：XML期刊测试</style></title>
    <secondary-title><style>构造样例学报</style></secondary-title>
  </titles>
  <contributors>
    <authors>
      <author><style>张三</style></author>
      <author><style>李四</style></author>
    </authors>
  </contributors>
  <dates><year><style>2024</style></year></dates>
  <volume><style>12</style></volume>
  <number><style>3</style></number>
  <pages><style>10-20</style></pages>
  <language><style>中文</style></language>
  <electronic-resource-num><style>10.5555/xml-jour-01</style></electronic-resource-num>
  <notes><style>私有笔记</style></notes>
  <urls><pdf-urls><url>internal-pdf://sample.pdf</url></pdf-urls></urls>
</record>
<record>
  <ref-type name="Thesis">32</ref-type>
  <titles><title><style>构造样例：XML硕士论文</style></title></titles>
  <contributors><authors><author><style>张三</style></author></authors></contributors>
  <publisher><style>样例大学</style></publisher>
  <work-type><style>硕士学位论文</style></work-type>
  <dates><year><style>2023</style></year></dates>
</record>
</records></xml>
"""

SAMPLE_NOTEEXPRESS = """{Reference Type}: Journal Article
{Title}: 构造样例：NoteExpress期刊测试
{Author}: 张三
{Author}: 李四
{Journal}: 构造样例学报
{Year}: 2024
{Volume}: 12
{Issue}: 3
{Pages}: 10-20
{Language}: 中文
{DOI}: 10.5555/ne-jour-01
{Custom Unknown}: 应被忽略的自定义字段
{Notes}: 私有笔记
{Attachment}: C:\\paper.pdf

{Reference Type}: Thesis
{Title}: 构造样例：NoteExpress硕士论文
{Author}: 张三
{Publisher}: 样例大学
{Type of Work}: 硕士学位论文
{Year}: 2023
"""

SAMPLE_REFWORKS = """RT Journal Article
T1 构造样例：RefWorks期刊测试
A1 张三
A1 李四
JF 构造样例学报
YR 2024
VO 12
IS 3
SP 10
OP 20
LA 中文
DO 10.5555/rw-jour-01
PMID 12345678
U10 应忽略的三字符扩展标签
NO 私有笔记

RT Dissertation/Thesis
T1 构造样例：RefWorks硕士论文
A1 张三
PB 样例大学
YR 2023
"""

SAMPLE_BIBTEX = """@article{zhang2024sample,
  title = {构造样例：BibTeX期刊测试},
  author = {张三 and 李四},
  journal = {构造样例学报},
  year = {2024},
  volume = {12},
  number = {3},
  pages = {10--20},
  language = {zh-CN},
  doi = {10.5555/bib-jour-01},
  note = {私有笔记},
  file = {:sample.pdf:PDF}
}

@mastersthesis{zhang2023thesis,
  title = {构造样例：BibTeX硕士论文},
  author = {张三},
  school = {样例大学},
  year = {2023}
}
"""


class TestDecodeBytes:
    def test_encodings_produce_identical_records(self) -> None:
        base = parse_file(SAMPLE_RIS.encode("utf-8"))
        assert base.encoding == "utf-8"
        assert base.problems == []

        variants = [
            (b"\xef\xbb\xbf" + SAMPLE_RIS.encode("utf-8"), "utf-8"),
            (SAMPLE_RIS.encode("utf-16"), "utf-16"),
            (b"\xfe\xff" + SAMPLE_RIS.encode("utf-16-be"), "utf-16"),
            (SAMPLE_RIS.encode("utf-16-le"), "utf-16"),
            (SAMPLE_RIS.encode("gb18030"), "gb18030"),
        ]
        for raw, expected_enc in variants:
            parsed = parse_file(raw)
            assert parsed.encoding == expected_enc
            assert parsed.format is ImportFormat.RIS
            assert parsed.problems == []
            assert len(parsed.records) == len(base.records)
            for a, b in zip(parsed.records, base.records, strict=True):
                assert a.fields == b.fields
                assert a.notes == b.notes
                assert a.attachments == b.attachments

    def test_damaged_utf8_stays_utf8_with_problem(self) -> None:
        raw = SAMPLE_RIS.encode("utf-8") + b"\xff"
        text, enc, problems = decode_bytes(raw)
        assert enc == "utf-8"
        assert "构造样例：中文期刊测试" in text
        assert len(problems) == 1
        assert problems[0].code == "encoding_damaged"
        assert problems[0].params == {"count": 1}

    def test_line_splitting_does_not_split_u2028(self) -> None:
        ris = "TY  - JOUR\r\nTI  - Constructed\u2028sample\r\nPY  - 2024\r\nER  -\r\n"
        parsed = parse_file(ris.encode("utf-8"))
        assert len(parsed.records) == 1
        by_name = {f.name: f for f in parsed.records[0].fields}
        assert by_name["year"].line == 3

    def test_refusals(self) -> None:
        with pytest.raises(ImportTooLarge) as exc_large:
            decode_bytes(b"a" * (MAX_IMPORT_BYTES + 1))
        assert exc_large.value.details["limit_mb"] == 10

        for empty in (b"", b"   \r\n\t ", b"\xef\xbb\xbf   "):
            with pytest.raises(ImportUnreadable) as exc_empty:
                decode_bytes(empty)
            assert exc_empty.value.details["reason"] == "empty"

        for binary in (b"\x00\x01\x02\x03", b"hello\x00world", b"TY  - JOUR\n" + b"a" * 500 + b"\x00"):
            with pytest.raises(ImportUnreadable) as exc_bin:
                decode_bytes(binary)
            assert exc_bin.value.details["reason"] == "binary"


class TestFormatDetectionAndFields:
    @pytest.mark.parametrize(
        ("sample", "expected_fmt", "expected_count"),
        [
            (SAMPLE_RIS, ImportFormat.RIS, 3),
            (SAMPLE_ENW, ImportFormat.ENDNOTE_TAGGED, 3),
            (SAMPLE_XML, ImportFormat.ENDNOTE_XML, 2),
            (SAMPLE_NOTEEXPRESS, ImportFormat.NOTEEXPRESS, 2),
            (SAMPLE_REFWORKS, ImportFormat.REFWORKS, 2),
            (SAMPLE_BIBTEX, ImportFormat.BIBTEX, 2),
        ],
    )
    def test_all_six_formats(self, sample: str, expected_fmt: ImportFormat, expected_count: int) -> None:
        parsed = parse_file(sample.encode("utf-8"))
        assert parsed.format is expected_fmt
        assert len(parsed.records) == expected_count
        first = parsed.records[0]
        fmap = _field_map(first)
        assert fmap["author"] == ["张三", "李四"]
        assert fmap["container"] == ["构造样例学报"]
        assert fmap["year"] == ["2024"]
        assert fmap["volume"] == ["12"]
        assert fmap["issue"] == ["3"]
        assert first.notes == 1
        if expected_fmt is not ImportFormat.REFWORKS:
            assert first.attachments == 1

        # RIS thesis ignores A2 as editor
        if expected_fmt is ImportFormat.RIS:
            thes = _field_map(parsed.records[1])
            assert "editor" not in thes
            assert thes["publisher"] == ["样例大学"]
            assert _field_map(parsed.records[2])["number"] == ["GB/T 00000-2024"]

    def test_endnote_without_pct0_splits_on_blank_lines(self) -> None:
        enw = "%T Constructed sample one\n%A Ada Example\n%D 2021\n\n%T Constructed sample two\n%A Ada Example\n%D 2022\n"
        parsed = parse_file(enw.encode("utf-8"))
        assert parsed.format is ImportFormat.ENDNOTE_TAGGED
        assert len(parsed.records) == 2
        assert _field_map(parsed.records[0])["title"] == ["Constructed sample one"]
        assert _field_map(parsed.records[1])["title"] == ["Constructed sample two"]

    def test_formatted_list_and_unrecognised_and_no_entries(self) -> None:
        gbt = "[1] 张三, 李四. 构造样例标题[J]. 构造样例学报, 2024, 12(3): 10-20.\n"
        with pytest.raises(ImportUnreadable) as exc_fmt:
            detect_format(gbt)
        assert exc_fmt.value.details["reason"] == "formatted_list"

        with pytest.raises(ImportUnreadable) as exc_unk:
            detect_format("Just some random plain text paragraph.")
        assert exc_unk.value.details["reason"] == "unrecognised"

        with pytest.raises(ImportUnreadable) as exc_none:
            parse_file(b"@comment{nothing bibliographic here}")
        assert exc_none.value.details["reason"] == "no_entries"

    def test_too_many_entries(self) -> None:
        many = ("TY  - JOUR\nTI  - Constructed sample\nER  -\n" * (MAX_IMPORT_ENTRIES + 1)).encode("utf-8")
        with pytest.raises(ImportTooMany) as exc:
            parse_file(many)
        assert exc.value.details == {"limit": MAX_IMPORT_ENTRIES, "count": MAX_IMPORT_ENTRIES + 1}


class TestRecoveryAndSafety:
    def test_ris_unterminated_and_outside_text_and_ctrl_z(self) -> None:
        ris = (
            "header noise line 1\n"
            "header noise line 2\n"
            "TY  - JOUR\n"
            "TI  - Constructed sample 1\n"
            "TY  - JOUR\n"
            "TI  - Constructed sample 2\n"
            "N1  - secret note\n"
            "continued secret note\n"
            "ER  -\n"
            "\x1a\n"
        )
        parsed = parse_file(ris.encode("utf-8"))
        assert len(parsed.problems) == 1
        assert parsed.problems[0].code == "text_outside_record"
        assert parsed.problems[0].line == 1
        assert parsed.problems[0].params == {"count": 2}
        assert len(parsed.records) == 2
        assert parsed.records[0].problems[0].code == "unterminated_record"
        assert parsed.records[0].problems[0].line == 3
        assert parsed.records[1].problems == []
        assert parsed.records[1].notes == 1
        # Note continuation must not leak into title
        assert _field_map(parsed.records[1])["title"] == ["Constructed sample 2"]

    def test_xml_isolation_and_safety(self) -> None:
        doctype_xml = (
            '<?xml version="1.0"?>\n'
            '<!DOCTYPE xml [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>\n'
            "<xml><records><record><titles><title>&xxe;</title></titles></record></records></xml>\n"
        )
        with pytest.raises(ImportUnreadable) as exc:
            parse_file(doctype_xml.encode("utf-8"))
        assert exc.value.details["reason"] == "unsafe_xml"

        billion_laughs = (
            '<?xml version="1.0"?>\n'
            '<!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>\n'
            "<xml><records><record><titles><title>&b;</title></titles></record></records></xml>\n"
        )
        with pytest.raises(ImportUnreadable) as exc2:
            parse_file(billion_laughs.encode("utf-8"))
        assert exc2.value.details["reason"] == "unsafe_xml"

        deep = "<a/>"
        open_tags = "".join(f"<n{i}>" for i in range(MAX_XML_DEPTH + 2))
        close_tags = "".join(f"</n{i}>" for i in reversed(range(MAX_XML_DEPTH + 2)))
        mixed = (
            "<xml><records>\n"
            "<record><titles><title>Constructed sample good 1</title></titles></record>\n"
            "<record>\n  <titles><title>Unclosed</titles>\n</record>\n"
            f"<record><titles><title>Deep</title></titles>{open_tags}{deep}{close_tags}</record>\n"
            "<record><titles><title>Constructed sample good 2</title></titles></record>\n"
            "</records></xml>\n"
        )
        parsed = parse_file(mixed.encode("utf-8"))
        assert len(parsed.records) == 4
        assert parsed.records[0].broken is None
        assert parsed.records[1].broken == "syntax"
        assert parsed.records[1].broken_line == 4
        assert parsed.records[2].broken == "too_deep"
        assert parsed.records[3].broken is None
        assert _field_map(parsed.records[3])["title"] == ["Constructed sample good 2"]

    def test_linear_time_2000_records_and_hostile_inputs(self) -> None:
        two_k = b"".join(
            f"TY  - JOUR\nTI  - Constructed sample same title\nAU  - Li, A\nPY  - 2020\nDO  - 10.5555/{i}\nER  -\n".encode()
            for i in range(2000)
        )
        t0 = time.monotonic()
        parsed = parse_file(two_k)
        recs = convert_records(parsed)
        prev = preview_json(parsed, recs, DuplicateIndex())
        assert prev["counts"]["new"] == 2000
        assert time.monotonic() - t0 < 10.0

        # Helper to build a hostile payload of ~size bytes (capped below MAX_IMPORT_BYTES).
        def fill(head: bytes, unit: bytes, tail: bytes = b"", size: int = 3 * 1024 * 1024) -> bytes:
            reps = max(1, (size - len(head) - len(tail)) // len(unit))
            return head + unit * reps + tail

        # Tagged formats with >= 1,000,000 short continuation lines (including dropped notes)
        one_m_lines = b"x\n" * 1_000_000
        hostile_cases: list[tuple[str, bytes]] = [
            ("ris_cont", b"TY  - JOUR\nTI  - a\n" + one_m_lines + b"ER  - \n"),
            ("ris_cont_ab", b"TY  - JOUR\nTI  - a\nAB  - b\n" + b"word word\n" * 500_000),
            ("ris_cont_note", b"TY  - JOUR\nTI  - a\nN1  - secret\n" + one_m_lines + b"ER  - \n"),
            ("enw_cont", b"%0 Journal Article\n%T a\n%X b\n" + one_m_lines),
            ("ne_cont", b"{Reference Type}: Journal Article\n{Title}: a\n" + one_m_lines),
            ("rw_cont", b"RT Journal Article\nT1 a\n" + one_m_lines),
            # Author and multi-valued field floods
            ("ris_authors", fill(b"TY  - JOUR\nTI  - a\n", b"AU  - Li, A\n")),
            ("ris_oneauthor", fill(b"TY  - JOUR\nTI  - a\nAU  - ", b"a;", b"\n")),
            ("ris_longau", fill(b"TY  - JOUR\nTI  - a\nAU  - A ", b"B ", b"\n")),
            ("ris_url", fill(b"TY  - JOUR\nTI  - a\n", b"UR  - x\n")),
            ("ris_kw", fill(b"TY  - JOUR\nTI  - a\n", b"KW  - x\n")),
            (
                "xml_many",
                fill(
                    b"<xml><records><record><titles><title>t</title></titles><contributors><authors>",
                    b"<author>Li, A</author>",
                    b"</authors></contributors></record></records></xml>",
                ),
            ),
            # BibTeX hostile inputs
            ("bib_braces", fill(b"@article{a, title={", b"{")),
            ("bib_quotes", fill(b'@article{a, title="', b'{"')),
            ("bib_accents", fill(b"@article{a, title={", b"\\'", b"}}")),
            ("bib_accents_br", fill(b"@article{a, title={", b"\\'{", b"}}")),
            ("bib_nest", b"@article{a, title={" + b"{\\'" * 3000 + b"e" + b"}" * 3000 + b"}}"),
            ("bib_hash", fill(b"@article{a, title=", b"a#")),
            ("bib_strings", fill(b"@article{a,title={x}}\n", b"@string{a=b # b}\n")),
            (
                "bib_string_chain",
                fill(b"@string{a={" + b"x" * 1000 + b"}}\n", b"@string{a=a#a}\n", b"@article{k,title=a}"),
            ),
            ("bib_ands", fill(b"@article{a, title={t}, author={", b"a and ", b"}}")),
            ("bib_spaces", fill(b"@article{a, title={t}, author={a", b" ", b"b}}")),
            # Under-cap BibTeX author cases so split_bibtex_authors actually runs on huge spaces/ands
            ("bib_spaces_undercap", b"@article{a, title={t}, author={a" + b" " * 90_000 + b"b}}"),
            ("bib_ands_undercap", b"@article{a, title={t}, author={" + b"a and " * 14_000 + b"others}}"),
            # XML hostile unclosed records
            ("xml_unclosed", b"<xml><records><titles></titles>" + b"<record>" * 2000 + b"x" * 1_000_000),
        ]
        for label, raw in hostile_cases:
            t0 = time.monotonic()
            parsed_h = parse_file(raw)
            recs_h = convert_records(parsed_h)
            preview_json(parsed_h, recs_h, DuplicateIndex())
            elapsed = time.monotonic() - t0
            assert len(parsed_h.records) >= 1, label
            assert elapsed < 10.0, f"{label} took {elapsed:.2f}s"

    def test_recursion_and_string_chain_return_result_without_exception(self) -> None:
        cases = [
            b"@article{a, title={" + b"\\'" * 50_000 + b"}}",
            b"@article{a, title={" + b"{\\'" * 3000 + b"e" + b"}" * 3000 + b"}}",
            b"@string{a={" + b"x" * 1000 + b"}}\n" + b"@string{a=a#a}\n" * 40 + b"@article{k, title=a}\n",
        ]
        for idx, raw in enumerate(cases):
            parsed = parse_file(raw)
            recs = convert_records(parsed)
            prev = preview_json(parsed, recs, DuplicateIndex())
            assert len(prev["items"]) == 1
            if idx == 2:
                assert parsed.records[0].broken == "too_long"
                assert prev["items"][0]["status"] == "invalid"
                assert any(
                    p["code"] == "broken_record" and p["params"].get("reason") == "too_long"
                    for p in prev["items"][0]["problems"]
                )


def test_all_import_and_verify_codes_have_en_and_zh_texts() -> None:
    translator = Translator()
    unreadable_reasons = (
        "empty",
        "binary",
        "unrecognised",
        "formatted_list",
        "unsafe_xml",
        "no_entries",
        "invalid_base64",
    )
    problem_codes = (
        "encoding_damaged",
        "text_outside_record",
        "unterminated_record",
        "broken_record",
        "hidden_characters",
        "field_shortened",
        "missing_title",
        "authors_incomplete",
        "bad_year",
        "unknown_type",
        "bad_doi",
        "url_ignored",
        "same_title",
    )
    broken_reasons = ("syntax", "unsafe_xml", "too_deep", "too_long")
    verify_outcomes = (
        "verified",
        "already",
        "not_verified",
        "not_checked",
        "duplicate",
        "missing",
        "retracted",
        "error",
    )

    required_keys = [
        *(f"errors.references.import_unreadable.reason.{r}" for r in unreadable_reasons),
        *(f"references.import.problem.{c}" for c in problem_codes),
        *(f"references.import.reason.{r}" for r in broken_reasons),
        *(f"references.import.format.{fmt.value}" for fmt in ImportFormat),
        *(f"references.verify.outcome.{o}" for o in verify_outcomes),
    ]

    for locale in ("en", "zh-CN"):
        cat = translator.catalog(locale)
        missing = [k for k in required_keys if not cat.get(k, "").strip()]
        assert missing == [], f"{locale} missing keys: {missing}"


# Hand-written in the shape that Zotero is understood to write (no real export was at hand).
ZOTERO_LIKE_RIS = """TY  - JOUR
TI  - Constructed journal article
AU  - Example, Ada
T2  - Constructed Journal
AB  - A constructed abstract about
US - China trade
DA  - 2024/05/01/
PY  - 2024
DO  - 10.5555/zot-1
DP  - Constructed Catalog
VL  - 3
IS  - 2
SP  - 1
EP  - 9
J2  - Constr. J.
LA  - en
SN  - 1234-5678
UR  - https://example.org/z
Y2  - 2024/06/01/
L1  - files/1/constructed.pdf
ER  -

TY  - BOOK
TI  - Constructed book
AU  - Example, Ada
T3  - Constructed Series
PY  - 2023
UR  - https://example.org/book
Y2  - 2024/06/02/
ER  -
"""


def test_unknown_and_further_standard_ris_tags_do_not_run_into_the_field_before_them() -> None:
    records = convert_records(parse_file(ZOTERO_LIKE_RIS.encode("utf-8")))
    article, book = records
    assert article.csl["URL"] == "https://example.org/z"
    assert book.csl["URL"] == "https://example.org/book"
    for rec in records:
        assert rec.csl["author"] == [{"family": "Example", "given": "Ada"}]
        assert "url_ignored" not in {p.code for p in rec.problems}
    assert article.csl["abstract"] == "A constructed abstract about US - China trade"


def test_a_made_up_ris_tag_and_its_continuation_are_dropped() -> None:
    text = "TY  - JOUR\nTI  - Constructed\nAU  - Example, Ada\nZZ  - x\nmore of x\nPY  - 2024\nER  -\n"
    (rec,) = convert_records(parse_file(text.encode("utf-8")))
    assert rec.csl["author"] == [{"family": "Example", "given": "Ada"}]


def test_endnote_xml_problem_line_is_the_physical_line_of_the_element() -> None:
    entity = (
        "<xml><records>\n"
        "<record><titles><title>C sample</title></titles><abstract>&#10;text</abstract>\n"
        "<dates><year>n.d.</year></dates>\n"
        "</record>\n"
        "</records></xml>\n"
    )
    (rec,) = convert_records(parse_file(entity.encode("utf-8")))
    assert [p.line for p in rec.problems if p.code == "bad_year"] == [3]

    markup = (
        "<xml><records>\n"
        "<record>\n"
        "<!-- a comment\n"
        "over two lines -->\n"
        "<titles><title>C sample</title></titles>\n"
        "<dates><year\n"
        '  note="x">n.d.</year></dates>\n'
        "</record>\n"
        "</records></xml>\n"
    )
    (rec,) = convert_records(parse_file(markup.encode("utf-8")))
    assert [p.line for p in rec.problems if p.code == "bad_year"] == [6]


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_same_title_text_names_the_first_author(locale: str) -> None:
    text = Translator().catalog(locale)["references.import.problem.same_title"]
    assert ("author" if locale == "en" else "作者") in text
