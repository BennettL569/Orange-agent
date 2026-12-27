from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.literature.errors import InvalidIdentifier
from orange_core.literature.identifiers import (
    KeyScheme,
    arxiv_doi,
    arxiv_id_from_doi,
    canonical_key,
    make_key,
    match_key,
    normalize_arxiv_id,
    normalize_dblp_key,
    normalize_doi,
    normalize_openalex_id,
    normalize_openreview_id,
    normalize_orcid,
    normalize_pmid,
    parse_identifier,
    parse_key,
    quoted_keys,
    split_arxiv_version,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.1038/nature14539", "10.1038/nature14539"),
        ("https://doi.org/10.48550/arXiv.1706.03762", "10.48550/arxiv.1706.03762"),
        ("http://dx.doi.org/10.1016/S0140-6736(97)11096-0", "10.1016/s0140-6736(97)11096-0"),
        ("doi:10.1609/AAAI.V38I16.29728", "10.1609/aaai.v38i16.29728"),
        ("DOI: 10.1000/xyz.", "10.1000/xyz"),
        ("https://doi.org/10.1000%2Fabc", "10.1000/abc"),
        ("  10.1000/abc;  ", "10.1000/abc"),
        ("not a doi", None),
        ("10.12/too-short-prefix", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_doi(raw: str | None, expected: str | None) -> None:
    assert normalize_doi(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1706.03762", "1706.03762"),
        ("1706.03762v7", "1706.03762"),
        ("arXiv:1512.03385v1", "1512.03385"),
        ("https://arxiv.org/abs/1706.03762v5", "1706.03762"),
        ("http://arxiv.org/abs/hep-th/9711200v3", "hep-th/9711200"),
        ("https://arxiv.org/pdf/2101.00001.pdf", "2101.00001"),
        ("https://export.arxiv.org/abs/1207.7214", "1207.7214"),
        # the subject class is not part of an old-style id (arXiv returns math/0309136)
        ("math.GT/0309136", "math/0309136"),
        ("math.gt/0309136v2", "math/0309136"),
        ("math/0309136", "math/0309136"),
        ("cond-mat.str-el/0612345", "cond-mat/0612345"),
        ("arXiv:math.GT/0309136", "math/0309136"),
        ("10.48550/arxiv.1706.03762", "1706.03762"),
        ("not_an_id", None),
        ("1706.0376", None),  # 5 digits after 2015-01
        ("1207.72140", None),  # 4 digits before 2015-01
        ("1713.00001", None),  # month 13
        ("1207.7214", "1207.7214"),
        ("", None),
    ],
)
def test_normalize_arxiv_id(raw: str, expected: str | None) -> None:
    assert normalize_arxiv_id(raw) == expected


def test_arxiv_versions() -> None:
    assert normalize_arxiv_id("1706.03762v7", keep_version=True) == "1706.03762v7"
    assert normalize_arxiv_id("1706.03762", keep_version=True) == "1706.03762"
    assert split_arxiv_version("hep-th/9711200v3") == ("hep-th/9711200", 3)
    assert split_arxiv_version("garbage") is None


def test_arxiv_doi_roundtrip() -> None:
    assert arxiv_doi("1706.03762") == "10.48550/arxiv.1706.03762"
    assert arxiv_id_from_doi("https://doi.org/10.48550/arXiv.1706.03762") == "1706.03762"
    assert arxiv_id_from_doi("10.48550/arxiv.math.gt/0309136") == "math/0309136"
    assert arxiv_doi("math/0309136") == "10.48550/arxiv.math/0309136"


def test_old_style_subject_class_gives_the_same_key() -> None:
    assert make_key("arxiv", "math.GT/0309136") == make_key("arxiv", "math/0309136") == "arxiv:math/0309136"
    assert parse_identifier("https://arxiv.org/abs/math.GT/0309136v1") == (KeyScheme.ARXIV, "math/0309136")
    assert arxiv_id_from_doi("10.1038/nature14539") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://openalex.org/W2626778328", "W2626778328"),
        ("w2626778328", "W2626778328"),
        ("https://api.openalex.org/works/W1", "W1"),
        ("A5084254760", None),
        ("", None),
    ],
)
def test_normalize_openalex(raw: str, expected: str | None) -> None:
    assert normalize_openalex_id(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17", "conf/nips/VaswaniSPUJGKP17"),
        ("https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.html", "conf/nips/VaswaniSPUJGKP17"),
        ("dblp.uni-trier.de/rec/journals/corr/abs-1706-03762.bib", "journals/corr/abs-1706-03762"),
        ("conf/aaai/0011LH024", "conf/aaai/0011LH024"),
        ("nokey", None),
        ("conf/nips/<script>", None),
        ("conf/nips/a b", None),
    ],
)
def test_normalize_dblp(raw: str, expected: str | None) -> None:
    assert normalize_dblp_key(raw) == expected


def test_normalize_orcid() -> None:
    assert normalize_orcid("https://orcid.org/0000-0002-7794-2085") == "0000-0002-7794-2085"
    assert normalize_orcid("http://orcid.org/0000-0002-1694-233x") == "0000-0002-1694-233X"
    assert normalize_orcid("nope") is None


@pytest.mark.parametrize(
    ("ids", "expected"),
    [
        ({"doi": "10.1038/X", "arxiv": "1706.03762", "openalex": "W1", "dblp": "conf/a/b"}, "doi:10.1038/x"),
        ({"doi": "10.48550/arXiv.1706.03762", "openalex": "W1"}, "arxiv:1706.03762"),
        ({"arxiv": "1706.03762v3", "openalex": "W1", "dblp": "conf/a/b"}, "arxiv:1706.03762"),
        ({"openalex": "https://openalex.org/W9", "dblp": "conf/a/b"}, "openalex:W9"),
        ({"dblp": "https://dblp.org/rec/conf/a/b"}, "dblp:conf/a/b"),
        ({"doi": "garbage", "dblp": "conf/a/b"}, "dblp:conf/a/b"),
        ({}, None),
    ],
)
def test_canonical_key_precedence(ids: dict[str, str], expected: str | None) -> None:
    assert canonical_key(**ids) == expected


def test_make_and_parse_key() -> None:
    assert make_key("doi", "https://doi.org/10.1038/NATURE14539") == "doi:10.1038/nature14539"
    assert make_key(KeyScheme.DOI, "10.48550/arXiv.1706.03762") == "arxiv:1706.03762"
    assert parse_key("arxiv:1706.03762v2") == (KeyScheme.ARXIV, "1706.03762")
    assert parse_key("DOI:10.1038/X") == (KeyScheme.DOI, "10.1038/x")
    assert parse_key("openalex:w1") == (KeyScheme.OPENALEX, "W1")
    with pytest.raises(InvalidIdentifier):
        parse_key("isbn:123")
    with pytest.raises(InvalidIdentifier):
        parse_key("doi:")
    with pytest.raises(InvalidIdentifier):
        make_key("arxiv", "not_an_id")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("doi:10.1038/nature14539", (KeyScheme.DOI, "10.1038/nature14539")),
        ("https://doi.org/10.1038/nature14539", (KeyScheme.DOI, "10.1038/nature14539")),
        ("10.48550/arXiv.1706.03762", (KeyScheme.ARXIV, "1706.03762")),
        ("arXiv:1706.03762", (KeyScheme.ARXIV, "1706.03762")),
        ("https://arxiv.org/abs/1706.03762v7", (KeyScheme.ARXIV, "1706.03762")),
        ("1706.03762", (KeyScheme.ARXIV, "1706.03762")),
        ("W2626778328", (KeyScheme.OPENALEX, "W2626778328")),
        ("https://openalex.org/W2626778328", (KeyScheme.OPENALEX, "W2626778328")),
        ("dblp:conf/nips/VaswaniSPUJGKP17", (KeyScheme.DBLP, "conf/nips/VaswaniSPUJGKP17")),
        ("https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17", (KeyScheme.DBLP, "conf/nips/VaswaniSPUJGKP17")),
        ("conf/nips/VaswaniSPUJGKP17", (KeyScheme.DBLP, "conf/nips/VaswaniSPUJGKP17")),
        ("Attention is all you need", None),
        ("doi:nonsense", None),
        ("", None),
    ],
)
def test_parse_identifier(text: str, expected: tuple[KeyScheme, str] | None) -> None:
    assert parse_identifier(text) == expected


_doi_suffix = st.text(alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyzABCDEFGHIJ0123456789-._()/:"), min_size=1, max_size=30)


@given(prefix=st.integers(min_value=1000, max_value=999999999), suffix=_doi_suffix)
def test_normalize_doi_is_idempotent_and_lowercase(prefix: int, suffix: str) -> None:
    raw = f"10.{prefix}/{suffix}"
    norm = normalize_doi(raw)
    if norm is None:
        return
    assert norm == norm.lower()
    assert normalize_doi(norm) == norm
    assert normalize_doi(f"https://doi.org/{raw}") == norm


@given(year=st.integers(min_value=7, max_value=99), month=st.integers(min_value=1, max_value=12),
       number=st.integers(min_value=1, max_value=99999), version=st.integers(min_value=1, max_value=20))
def test_arxiv_id_any_version_same_key(year: int, month: int, number: int, version: int) -> None:
    yymm = f"{year:02d}{month:02d}"
    ident = f"{yymm}.{number:05d}" if int(yymm) >= 1501 else f"{yymm}.{number % 10000:04d}"
    assert make_key("arxiv", f"{ident}v{version}") == f"arxiv:{ident}"
    assert make_key("doi", arxiv_doi(ident)) == f"arxiv:{ident}"


# --- PubMed / OpenReview (p07a) ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("32015507", "32015507"),
        ("PMID: 32015507", "32015507"),
        ("pmid:32015507", "32015507"),
        ("https://pubmed.ncbi.nlm.nih.gov/32015507/", "32015507"),
        ("https://www.ncbi.nlm.nih.gov/pubmed/32015507", "32015507"),
        ("https://europepmc.org/article/MED/32015507", "32015507"),
        ("europepmc.org/abstract/MED/32015507", "32015507"),
        ("0123", None),  # PubMed ids have no leading zero
        ("1234567890", None),  # at most nine digits
        ("PMC7092803", None),  # a PMC id is not a PMID
        ("", None),
        (None, None),
    ],
)
def test_normalize_pmid(raw: str | None, expected: str | None) -> None:
    assert normalize_pmid(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("gbxhesw4UH", "gbxhesw4UH"),  # case is kept: ids are case-sensitive
        ("https://openreview.net/forum?id=gbxhesw4UH", "gbxhesw4UH"),
        ("https://openreview.net/pdf?id=gbxhesw4UH&noteId=x", "gbxhesw4UH"),
        ("openreview.net/forum?id=rJ4km2R5t7", "rJ4km2R5t7"),
        ("abc", None),
        ("https://openreview.net/forum?id=a b", None),
        (None, None),
    ],
)
def test_normalize_openreview_id(raw: str | None, expected: str | None) -> None:
    assert normalize_openreview_id(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pmid:32015507", (KeyScheme.PMID, "32015507")),
        ("PMID: 32015507", (KeyScheme.PMID, "32015507")),
        ("https://pubmed.ncbi.nlm.nih.gov/32015507/", (KeyScheme.PMID, "32015507")),
        ("https://europepmc.org/article/MED/32015507", (KeyScheme.PMID, "32015507")),
        ("openreview:gbxhesw4UH", (KeyScheme.OPENREVIEW, "gbxhesw4UH")),
        ("https://openreview.net/forum?id=gbxhesw4UH", (KeyScheme.OPENREVIEW, "gbxhesw4UH")),
        ("32015507", None),  # a bare number is never taken for a PMID
        ("https://openreview.net/forum?id=", None),
    ],
)
def test_parse_identifier_pmid_and_openreview(text: str, expected: tuple[KeyScheme, str] | None) -> None:
    assert parse_identifier(text) == expected


def test_keys_and_precedence_of_pmid_and_openreview() -> None:
    assert make_key("pmid", "PMID: 32015507") == "pmid:32015507"
    assert make_key(KeyScheme.OPENREVIEW, "https://openreview.net/forum?id=gbxhesw4UH") == "openreview:gbxhesw4UH"
    assert parse_key("pmid:32015507") == (KeyScheme.PMID, "32015507")
    assert parse_key("openreview:gbxhesw4UH") == (KeyScheme.OPENREVIEW, "gbxhesw4UH")
    with pytest.raises(InvalidIdentifier):
        parse_key("pmid:0123")
    # DOI > arXiv > OpenAlex > dblp > PMID > OpenReview: the existing keys do not change
    assert canonical_key(doi="10.1000/x", pmid="1", openreview="gbxhesw4UH") == "doi:10.1000/x"
    assert canonical_key(arxiv="1706.03762", pmid="1") == "arxiv:1706.03762"
    assert canonical_key(openalex="W1", pmid="1") == "openalex:W1"
    assert canonical_key(dblp="conf/nips/VaswaniSPUJGKP17", pmid="1") == "dblp:conf/nips/VaswaniSPUJGKP17"
    assert canonical_key(pmid="32015507", openreview="gbxhesw4UH") == "pmid:32015507"
    assert canonical_key(openreview="gbxhesw4UH") == "openreview:gbxhesw4UH"
    assert canonical_key(doi="10.48550/arXiv.1706.03762", pmid="1") == "arxiv:1706.03762"


KNOWN = {"doi:10.1016/s0893-6080(05)80131-5", "arxiv:2607.00768", "openreview:TCkshxuQ7u", "doi:10.1000/real"}


@pytest.mark.parametrize(
    ("text", "keys"),
    [
        ("（arxiv:2607.00768）表明低选择率下会失效；见 doi:10.1000/real，另见", ["arxiv:2607.00768", "doi:10.1000/real"]),
        ("已有工作arxiv:2607.00768、openreview:TCkshxuQ7u。", ["arxiv:2607.00768", "openreview:TCkshxuQ7u"]),
        ("(doi:10.1016/S0893-6080(05)80131-5)", ["doi:10.1016/s0893-6080(05)80131-5"]),
        ("[arXiv:2607.00768v2](https://a.b)", ["arxiv:2607.00768"]),
        ("**openreview:TCkshxuQ7u**, `doi:10.1000/real`.", ["openreview:TCkshxuQ7u", "doi:10.1000/real"]),
        ("doi:10.1000/real;arxiv:2607.00768,x", ["doi:10.1000/real", "arxiv:2607.00768"]),
        # a longer key is another work, not the known one
        ("arxiv:2607.007681 doi:10.1000/real.v2 doi:10.1000/real-x", ["arxiv:2607.007681", "doi:10.1000/real.v2", "doi:10.1000/real-x"]),
        ("doi:10.9999/x(05)1) doi:10.9999/y(见) doi:10.9999/z.", ["doi:10.9999/x(05)1", "doi:10.9999/y", "doi:10.9999/z"]),
        ("arxiv: 见正文 doi:) none", []),
    ],
)  # fmt: skip
def test_quoted_keys(text: str, keys: list[str]) -> None:
    assert [key for _start, _end, key in quoted_keys(text, KNOWN)] == keys


@given(st.text(alphabet="doiarxv:10./(),;[]）。，中 2607.00768", max_size=80))
def test_quoted_keys_are_ordered_ascii_spans(text: str) -> None:
    pos = 0
    for start, end, key in quoted_keys(text, {"arxiv:2607.00768"}):
        assert pos <= start < end <= len(text)
        assert text[start:end].isascii() and ":" in text[start:end] and key
        pos = end


def test_match_key() -> None:
    assert match_key("arXiv:2607.00768v3", KNOWN) == "arxiv:2607.00768"
    assert match_key("doi:10.48550/arXiv.2607.00768", KNOWN) == "arxiv:2607.00768"
    assert match_key("arxiv:2607.00769", KNOWN) is None and match_key("no key", KNOWN) is None
