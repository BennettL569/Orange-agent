from __future__ import annotations

import pytest
from orange_core.literature.matching import (
    author_overlap,
    authors_compatible,
    check_candidate,
    claimed_surname,
    group_duplicates,
    ids_conflict,
    normalize_title,
    same_work,
    surname_matches,
    title_similarity,
)
from orange_core.literature.model import Author, Work, WorkType, merge_works


def W(**kw: object) -> Work:
    base: dict[str, object] = {"title": "Attention Is All You Need", "year": 2017}
    base.update(kw)
    return Work.model_validate(base)


def test_normalize_title() -> None:
    assert normalize_title("Attention is All you Need.") == "attention is all you need"
    assert normalize_title("BERT: Pre-training of  Deep\nTransformers") == "bert pre training of deep transformers"
    assert normalize_title("Schölkopf’s Kernels") == "scholkopf s kernels"
    assert normalize_title(None) == ""


def test_title_similarity() -> None:
    assert title_similarity("Attention Is All You Need", "Attention is All you Need.") == 1.0
    assert title_similarity("Attention Is All You Need", "Attention Is All You Want") < 0.95
    assert title_similarity("A", "") == 0.0
    assert title_similarity("Deep learning", "Language models are few-shot learners") < 0.5


@pytest.mark.parametrize(
    ("claimed", "surname"),
    [
        ("Vaswani, A.", "vaswani"),
        ("A. Vaswani", "vaswani"),
        ("Vaswani A", "vaswani"),
        ("Ashish Vaswani", "vaswani"),
        ("Vaswani", "vaswani"),
        ("J. D. van der Waals", "waals"),
        ("van der Waals, J. D.", "vanderwaals"),
        ("Schölkopf, B.", "scholkopf"),
        ("et al.", None),
        ("", None),
        ("张三", "张三"),
        (Author(family="Wakefield", given="AJ"), "wakefield"),
    ],
)
def test_claimed_surname(claimed: str | Author, surname: str | None) -> None:
    assert claimed_surname(claimed) == surname


@pytest.mark.parametrize(
    ("claimed", "author", "expected"),
    [
        ("vaswani", Author(family="Vaswani", given="Ashish"), True),
        ("gomez", Author(family="N.Gomez", given="Aidan"), True),  # Crossref oddity
        ("waals", Author(family="van der Waals", given="J."), True),
        ("vanderwaals", Author(family="van der Waals", given="J."), True),
        ("scholkopf", Author(family="Schölkopf", given="Bernhard"), True),
        ("vaswanl", Author(family="Vaswani"), True),  # OCR-ish typo, fuzzy
        ("張三".lower(), Author(family="张", given="三"), False),
        ("张三", Author(family="张", given="三"), True),
        ("smith", Author(family="Vaswani"), False),
        ("li", Author(family="Liu"), False),
        ("", Author(family="Vaswani"), False),
    ],
)
def test_surname_matches(claimed: str, author: Author, expected: bool) -> None:
    assert surname_matches(claimed, author) is expected


def test_author_overlap() -> None:
    found = [Author(family="Vaswani"), Author(family="Shazeer"), Author(family="Parmar")]
    assert author_overlap(["Vaswani, A.", "Shazeer, N."], found) == 1.0
    assert author_overlap(["Vaswani", "Smith"], found) == 0.5
    assert author_overlap(["Smith", "Jones"], found) == 0.0
    assert author_overlap(["et al."], found) is None
    assert author_overlap(["Vaswani"], []) is None


@pytest.mark.parametrize(
    ("kw", "failures", "unchecked"),
    [
        ({}, [], []),
        ({"title": "Attention is all you need"}, [], []),
        ({"title": "Attention is all you want and more"}, ["title"], []),
        ({"authors": ["Vaswani"]}, [], []),
        ({"authors": ["Smith", "Jones"]}, ["authors"], []),
        ({"year": 2018}, [], []),
        ({"year": 2016}, [], []),
        ({"year": 2019}, ["year"], []),
        ({"title": "Totally different", "authors": ["Smith"], "year": 2010}, ["title", "authors", "year"], []),
    ],
)
def test_check_candidate_rules(kw: dict, failures: list[str], unchecked: list[str]) -> None:
    work = W(ids={"arxiv": "1706.03762"}, authors=[{"family": "Vaswani", "given": "A"}])
    check = check_candidate(work, **kw)
    assert check.failures == failures
    assert check.unchecked == unchecked
    assert check.passed is (not failures)


def test_check_candidate_unchecked_data() -> None:
    work = W(ids={"arxiv": "1706.03762"}, year=None)
    check = check_candidate(work, authors=["Vaswani"], year=2017)
    assert check.passed
    assert check.unchecked == ["authors", "year"]
    assert check.year_delta is None


def test_check_candidate_records_numbers() -> None:
    work = W(ids={"arxiv": "1706.03762"}, authors=[{"family": "Vaswani"}], year=2025)
    check = check_candidate(work, title="Attention is all you need", authors=["Vaswani", "Smith"], year=2017)
    assert check.title_score == 1.0
    assert check.author_overlap == 0.5
    assert check.year_delta == 8
    assert check.failures == ["year"]


def test_ids_conflict_and_same_work() -> None:
    a = W(ids={"doi": "10.65215/r5bs2d54"}, year=2025)
    b = W(ids={"doi": "10.65215/ysbyhc05"}, year=2025)
    c = W(ids={"arxiv": "1706.03762"})
    d = W(ids={"dblp": "conf/nips/VaswaniSPUJGKP17"}, title="Attention is All you Need")
    e = W(ids={"doi": "10.48550/arxiv.1706.03762", "openalex": "W1"})
    assert ids_conflict(a, b)
    assert not same_work(a, b)  # same title, distinct real DOIs
    assert not same_work(a, c)  # year 2025 vs 2017
    assert same_work(c, d)  # title + year
    assert same_work(c, e)  # shared arXiv id via the DataCite DOI
    assert not ids_conflict(c, e)
    f = W(ids={"arxiv": "1512.03385"})
    assert ids_conflict(c, f) and not same_work(c, f)


def test_group_duplicates() -> None:
    works = [
        W(ids={"arxiv": "1706.03762"}, sources_seen=["arxiv"]),
        W(ids={"doi": "10.65215/r5bs2d54"}, year=2025, sources_seen=["crossref"]),
        W(ids={"openalex": "W2626778328", "doi": "10.48550/arxiv.1706.03762"}, sources_seen=["openalex"]),
        W(ids={"dblp": "conf/nips/VaswaniSPUJGKP17"}, title="Attention is All you Need", sources_seen=["dblp"]),
        W(ids={"doi": "10.65215/ysbyhc05"}, year=2025, sources_seen=["crossref"]),
        W(ids={"doi": "10.1000/other"}, title="Something else entirely", sources_seen=["crossref"]),
    ]
    assert group_duplicates(works) == [[0, 2, 3], [1], [4], [5]]


def test_group_duplicates_title_match_does_not_bridge_conflicts() -> None:
    works = [
        W(ids={"doi": "10.1000/a"}),
        W(ids={"dblp": "conf/x/y"}),
        W(ids={"doi": "10.1000/b"}),
    ]
    groups = group_duplicates(works)
    # the dblp record may join one of the DOI records, but the two DOIs never end up together
    assert all(not ({0, 2} <= set(g)) for g in groups)
    assert sorted(i for g in groups for i in g) == [0, 1, 2]


# --- regressions (review of 2026-11-27) -----------------------------------------------------


@pytest.mark.parametrize(
    ("claimed", "found"),
    [
        ("Chen", "Cheng"),
        ("Cheng", "Chen"),
        ("Yang", "Yan"),
        ("Zhang", "Zhan"),
        ("Hang", "Zhang"),
        ("Huang", "Hung"),
        ("Lee", "Klee"),
        ("Smith", "Goldsmith"),
        ("Mann", "Hartmann"),
        ("Wang", "Wong"),
        ("Liu", "Lu"),
    ],
)
def test_distinct_surnames_do_not_match(claimed: str, found: str) -> None:
    """Common (Chinese) surnames differ by one letter; a suffix is not a surname."""
    assert surname_matches(claimed_surname(claimed) or "", Author(family=found, given="X.")) is False


@pytest.mark.parametrize(
    ("claimed", "found", "expected"),
    [
        ("N.Gomez", Author(family="Gomez", given="Aidan N."), True),  # initials glued to the name
        ("J.-P. Sartre", Author(family="Sartre", given="Jean-Paul"), True),
        ("Gomez", Author(family="N.Gomez"), True),
        ("Krizhevsky", Author(family="Krizhevksy"), False),  # two edits (transposition)
        ("Krizhevsky", Author(family="Krizhevskiy"), True),  # one edit in a long name
        ("Vaswani", Author(family="Waswani"), False),  # first letter differs
        ("Zhang San", Author(family="Zhang", given="San"), False),  # "San" is not the surname Zhang
        ("San Zhang", Author(family="Zhang", given="San"), True),
        ("ZhangSan", Author(family="Zhang", given="San"), True),  # pinyin written without a space
    ],
)
def test_surname_tolerances(claimed: str, found: Author, expected: bool) -> None:
    assert surname_matches(claimed_surname(claimed) or "", found) is expected


def test_wrong_authors_with_similar_surnames_fail_the_check() -> None:
    work = W(ids={"doi": "10.1000/x"}, title="Some Title Here", year=2020,
             authors=[{"family": "Cheng", "given": "L."}, {"family": "Yan", "given": "M."}])
    assert author_overlap(["Chen, L.", "Yang, M."], work.authors) == 0.0
    check = check_candidate(work, title="Some Title Here", authors=["Chen, L.", "Yang, M."], year=2020)
    assert check.failures == ["authors"]
    smith = W(ids={"doi": "10.1000/y"}, title="Some Title Here", year=2020,
              authors=[{"family": "Goldsmith", "given": "J."}, {"family": "Cheng", "given": "L."}])
    assert check_candidate(smith, title="Some Title Here", authors=["Smith", "Chen"], year=2020).failures == ["authors"]


LECUN = dict(
    ids={"doi": "10.1038/nature14539", "openalex": "W1919"}, title="Deep learning", year=2015, venue="Nature",
    type="journal-article", sources_seen=["openalex"],
    authors=[{"family": "LeCun", "given": "Yann"}, {"family": "Bengio", "given": "Yoshua"}, {"family": "Hinton", "given": "Geoffrey"}],
)
GOODFELLOW = dict(
    ids={"openalex": "W2222"}, title="Deep Learning", year=2016, venue="MIT Press", type="book", sources_seen=["openalex"],
    authors=[{"family": "Goodfellow", "given": "Ian"}, {"family": "Bengio", "given": "Yoshua"},
             {"family": "Courville", "given": "Aaron"}, {"family": "Bach", "given": "Francis"}],
)


def test_generic_titles_of_different_works_are_not_merged() -> None:
    lecun, goodfellow = W(**LECUN), W(**GOODFELLOW)
    assert ids_conflict(lecun, goodfellow)  # two published OpenAlex records
    assert not authors_compatible(lecun, goodfellow)
    assert group_duplicates([lecun, goodfellow]) == [[0], [1]]
    # the same pair without OpenAlex ids: the authors still tell them apart
    a = lecun.model_copy(update={"ids": lecun.ids.model_copy(update={"openalex": None})})
    b = W(**{**GOODFELLOW, "ids": {"dblp": "books/daglib/0040158"}, "sources_seen": ["dblp"]})
    assert not ids_conflict(a, b) and not same_work(a, b)
    intro = [W(ids={"openalex": "W1"}, title="Introduction", year=2020, authors=[{"family": "Smith"}]),
             W(ids={"openalex": "W2"}, title="Introduction", year=2021, authors=[{"family": "Zhang"}])]
    assert group_duplicates(intro) == [[0], [1]]
    editorials = [W(ids={"openalex": "W3"}, title="Editorial", year=2020, authors=[{"family": "Smith"}], type="journal-article"),
                  W(ids={"openalex": "W4"}, title="Editorial", year=2021, authors=[{"family": "Smith"}], type="journal-article")]
    assert group_duplicates(editorials) == [[0], [1]]  # same editor, two editorials


def test_preprint_and_published_records_of_one_paper_still_merge() -> None:
    corr = W(ids={"dblp": "journals/corr/VaswaniSPUJGKP17", "arxiv": "1706.03762"}, type="preprint",
             authors=[{"family": "Vaswani"}, {"family": "Shazeer"}], sources_seen=["dblp"])
    nips = W(ids={"dblp": "conf/nips/VaswaniSPUJGKP17"}, title="Attention is All you Need", type="conference-paper",
             authors=[{"family": "Vaswani"}, {"family": "Shazeer"}], venue="NeurIPS", sources_seen=["dblp"])
    oa_preprint = W(ids={"openalex": "W1", "doi": "10.48550/arxiv.1706.03762"}, type="preprint", sources_seen=["openalex"])
    oa_published = W(ids={"openalex": "W2"}, type="conference-paper", authors=[{"family": "Vaswani", "given": "Ashish"}],
                     sources_seen=["openalex"])
    assert not ids_conflict(corr, nips) and same_work(corr, nips)
    assert group_duplicates([corr, nips, oa_preprint, oa_published]) == [[0, 1, 2, 3]]
    merged = merge_works([corr, nips, oa_preprint, oa_published])
    assert merged.key == "arxiv:1706.03762" and merged.type is WorkType.CONFERENCE_PAPER


def test_authors_compatible() -> None:
    a = W(ids={"doi": "10.1000/a"}, authors=[{"family": "Vaswani"}, {"family": "Shazeer"}])
    assert authors_compatible(a, W(ids={"doi": "10.1000/b"}, authors=[{"family": "Vaswani"}]))  # truncated list
    assert authors_compatible(a, W(ids={"doi": "10.1000/c"}))  # no authors: nothing to compare
    assert authors_compatible(a, W(ids={"doi": "10.1000/d"}, authors=[{"family": "Parmar"}, {"family": "Shazeer"}]))
    assert not authors_compatible(a, W(ids={"doi": "10.1000/e"}, authors=[{"family": "Smith"}, {"family": "Jones"}]))



def test_ids_conflict_of_pmids_and_openreview_ids() -> None:
    a = W(ids={"pmid": "32015507"})
    assert ids_conflict(a, W(ids={"pmid": "32015508"}))  # one record per PubMed article
    assert not ids_conflict(a, W(ids={"pmid": "32015507", "doi": "10.1038/s41586-020-2012-7"}))
    assert same_work(a, W(ids={"pmid": "32015507"}, title="Other spelling"))  # shared PMID
    # different OpenReview forums: two works, unless one of them is a preprint record
    paper = W(ids={"openreview": "gbxhesw4UH"}, type="conference-paper")
    other = W(ids={"openreview": "wFILOtxmxU"}, type="conference-paper")
    assert ids_conflict(paper, other)
    preprint = W(ids={"openreview": "wFILOtxmxU", "arxiv": "1706.03762"}, type="preprint")
    assert not ids_conflict(paper, preprint)
