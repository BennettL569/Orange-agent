from __future__ import annotations

import time

import pytest
from orange_core.literature.bibtex import (
    escape_latex,
    parse_bibtex,
    split_bibtex_authors,
    unescape_latex,
)
from orange_core.references.import_parse import parse_file
from orange_core.references.import_refs import convert_records


class TestUnescapeLatex:
    @pytest.mark.parametrize(
        "text",
        [
            r"a \ b { c } d & e % f $ g # h _ i ~ j ^ k",
            "Straße ø Ø æ Æ œ Œ å Å ł Ł ı Đ đ Ð ð Þ þ",
            "café naïve résumé über façade čapek ă ů ő ą ẹ í î ệ",
            "en–dash em—dash “double” a\u00a0b … «guillemets»",
        ],
    )
    def test_roundtrip_escape_latex(self, text: str) -> None:
        assert unescape_latex(escape_latex(text)) == text

    @pytest.mark.parametrize(
        ("src", "expected"),
        [
            (r"\'e", "é"),
            (r"\'{e}", "é"),
            (r"{\'e}", "é"),
            (r"\c{c}", "ç"),
            (r"\v s", "š"),
            (r"\v{s}", "š"),
            (r"{\i}", "ı"),
            (r"\'\i", "í"),
            (r"\'{\i}", "í"),
            (r"{\'{\i}}", "í"),
            (r"Schr{\"o}dinger and {BERT}", "Schrödinger and BERT"),
            (r"Unknown \foo command stays", r"Unknown \foo command stays"),
            (r"Keep \{literal\} braces", "Keep {literal} braces"),
            (r"Einstein's {Theory}", "Einstein's Theory"),
            (r"M\o ller", "Møller"),
        ],
    )
    def test_accent_and_brace_forms(self, src: str, expected: str) -> None:
        assert unescape_latex(src) == expected


class TestSplitBibtexAuthors:
    def test_braces_and_organisations(self) -> None:
        raw = r"Example, Ada and {Constructed Sample Consortium} and {Smith, Inc.} and {\'E}variste Galois and others"
        assert split_bibtex_authors(raw) == [
            ("Example, Ada", False),
            ("Constructed Sample Consortium", True),
            ("Smith, Inc.", True),
            ("Évariste Galois", False),
            ("others", False),
        ]

    def test_internal_and_inside_braces_not_split(self) -> None:
        raw = r"{Institute of Science and Technology} and {Foo} and {Bar}"
        assert split_bibtex_authors(raw) == [
            ("Institute of Science and Technology", True),
            ("Foo", True),
            ("Bar", True),
        ]


class TestParseBibtex:
    def test_strings_months_concatenation_parens_comments_and_first_wins(self) -> None:
        bib = r"""
% preamble comment ignored
@preamble{"\newcommand{\noopsort}[1]{}"}
@comment{This is a comment {with nested} braces}
@string{jname = "Journal of Constructed Samples"}
@string{full = jname # " (Online)"}

@ARTICLE(example2024sample,
  Title = {Constructed sample: {BERT} and {\"u}ber -- test},
  title = {Duplicate title ignored},
  Author = {Example, Ada and {Sample Research Group}},
  journal = full,
  Year = 2024,
  month = oct,
  doi = {10.5555/sample\_01\&a\%b\#c},
  url = {https://example.org/~user/a--b\_c},
  eprint = {2401.00001},
  archiveprefix = {arXiv},
)
"""
        recs = parse_bibtex(bib)
        assert len(recs) == 1
        rec = recs[0]
        assert rec.broken is None
        assert rec.entry_type == "article"
        assert rec.key == "example2024sample"
        assert rec.line == 8
        assert rec.fields["title"] == "Constructed sample: BERT and über – test"
        assert rec.fields["journal"] == "Journal of Constructed Samples (Online)"
        assert rec.fields["year"] == "2024"
        assert rec.fields["month"] == "October"
        assert rec.fields["doi"] == "10.5555/sample_01&a%b#c"
        assert rec.fields["url"] == "https://example.org/~user/a--b_c"
        assert rec.fields["eprint"] == "2401.00001"
        assert rec.raw["author"] == "Example, Ada and {Sample Research Group}"
        assert rec.field_lines["title"] == 9
        assert rec.field_lines["year"] == 13

    def test_quoted_values_with_nested_braces_and_escaped_quotes(self) -> None:
        bib = r'''
@inproceedings{example2023q,
  title = "Constructed sample Schr\"odinger and {Braced "Inner"}",
  year = "2023"
}
'''
        recs = parse_bibtex(bib)
        assert len(recs) == 1
        assert recs[0].broken is None
        assert recs[0].fields["title"] == 'Constructed sample Schrödinger and Braced "Inner"'

    def test_broken_chunk_isolated_from_neighbours(self) -> None:
        bib = (
            "@article{good1,\n"
            "  title = {Constructed sample one},\n"
            "  year = {2021}\n"
            "}\n"
            "@article{broken2,\n"
            "  title = {Unclosed brace\n"
            "@article{good3,\n"
            "  title = {Constructed sample three},\n"
            "  year = {2023}\n"
            "}\n"
        )
        recs = parse_bibtex(bib)
        assert len(recs) == 3
        assert recs[0].broken is None and recs[0].key == "good1" and recs[0].line == 1
        assert recs[1].broken == "syntax" and recs[1].key == "broken2" and recs[1].line == 5
        assert recs[2].broken is None and recs[2].key == "good3" and recs[2].line == 7

    def test_linear_time_on_hostile_unclosed_braces(self) -> None:
        hostile = "@article{bad, title = {" + ("{" * 500_000) + ("a" * 2_000_000)
        t0 = time.monotonic()
        recs = parse_bibtex(hostile)
        elapsed = time.monotonic() - t0
        assert len(recs) == 1
        assert recs[0].broken == "syntax"
        assert elapsed < 5.0

    def test_unescape_bounded_depth_string_chain_and_author_spaces(self) -> None:
        # Deep accent chains and nested brace accents never hit RecursionError
        t0 = time.monotonic()
        out1 = unescape_latex(r"\'" * 50_000)
        out2 = unescape_latex("{\\'" * 3000 + "e" + "}" * 3000)
        assert isinstance(out1, str) and isinstance(out2, str)
        assert time.monotonic() - t0 < 5.0

        # @string self-concatenation is capped and never blows up memory
        chain = "@string{a={" + ("x" * 1000) + "}}\n" + "@string{a=a#a}\n" * 50 + "@article{k, title=a}\n"
        recs = parse_bibtex(chain)
        assert len(recs) == 1
        assert recs[0].broken == "too_long"

        # Linear split_bibtex_authors on long whitespace and capped authors preserving trailing others
        t1 = time.monotonic()
        authors = split_bibtex_authors("Ada Example" + (" " * 100_000) + "Bob Sample")
        assert len(authors) == 1
        assert time.monotonic() - t1 < 5.0

        many = " and ".join(f"Author{i}" for i in range(600)) + " and others"
        capped = split_bibtex_authors(many, max_authors=501)
        assert len(capped) == 502
        assert capped[-1] == ("others", False)


def test_repeated_references_to_a_long_macro_are_bounded() -> None:
    fields = ",".join(f"f{i}=a" for i in range(20_000))
    text = "@string{a={" + "x" * 99_000 + "}}\n@article{k, title={t}, " + fields + "}\n@article{ok, title={t}}\n"
    records = parse_bibtex(text)
    assert [r.broken for r in records] == ["too_long", None]


@pytest.mark.parametrize(
    ("bad", "broken"),
    [
        ("@article{bad, title=é}", "syntax"),
        ("@article{bad, title={\\é}}", None),
        ("@article{bad, title={x}, year=２０２４}", "syntax"),
        ("@article{bad, title={x}, year=²}", "syntax"),
    ],
)
def test_non_ascii_input_never_trips_an_assertion(bad: str, broken: str | None) -> None:
    data = (bad + "\n@article{good, title={Constructed good}}\n").encode("utf-8")
    records = convert_records(parse_file(data))
    assert [r.key for r in parse_bibtex(data.decode("utf-8"))] == ["bad", "good"]
    assert parse_bibtex(data.decode("utf-8"))[0].broken == broken
    assert not records[1].invalid
    if broken is None:
        assert records[0].csl["title"] == "\\é"


def test_entries_inside_a_closed_multi_line_comment_or_preamble_are_ignored() -> None:
    text = (
        "@comment{\n"
        "@article{fake, title={Constructed comment-only entry}, year={2024}}\n"
        "}\n"
        "@article{real, title={Constructed real entry}, year={2025}}\n"
    )
    (rec,) = parse_bibtex(text)
    assert (rec.key, rec.line) == ("real", 4)
    assert len(parse_bibtex(text, max_entries=1)) == 1
    preamble = "@preamble(\n@article{fake, title={x}}\n) @article{after, title={y}}\n@article{real, title={z}}\n"
    assert [r.key for r in parse_bibtex(preamble)] == ["after", "real"]


def test_an_unclosed_comment_does_not_hide_the_entries_after_it() -> None:
    text = "@comment{\n@article{a, title={A}}\n@article{b, title={B}}\n"
    assert [r.key for r in parse_bibtex(text)] == ["a", "b"]


def test_a_string_inside_a_multi_line_comment_defines_nothing() -> None:
    text = "@comment{\n@string{jx = {Hidden Journal}}\n}\n@article{a, title={A}, journal=jx}\n"
    (rec,) = parse_bibtex(text)
    assert rec.fields["journal"] == "jx"


def test_many_never_closed_comments_stay_linear() -> None:
    text = "@comment{\n" * 500_000 + "@article{a, title={A}}\n"
    start = time.monotonic()
    assert [r.key for r in parse_bibtex(text)] == ["a"]
    assert time.monotonic() - start < 15.0


@pytest.mark.parametrize(
    ("latex", "plain"),
    [
        (r"\textit{In vivo} study", "In vivo study"),
        (r"{\em old} style", "old style"),
        (r"H\textsubscript{2}O", "H2O"),
        (r"\textless{}i\textgreater{}", "<i>"),
        (r"\textquotedblleft{}a\textquotedblright{} \textendash{} b", "“a” – b"),
        (r"$\mathrm{H}_2$", "$H_2$"),
        (r"\foo{a b}", r"\foo a b"),
    ],
)
def test_formatting_commands_are_removed_and_their_text_kept(latex: str, plain: str) -> None:
    assert unescape_latex(latex) == plain
