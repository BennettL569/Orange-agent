"""Citation-gate rules for titles, authors and years (plan §5.11; evals/README.md, the v0 findings and
the review of the fixes).

* a candidate whose title differs from the claim by a content word is not the cited work, however
  similar the two strings are; short titles need a higher similarity; spelling (British / American,
  plurals, acronyms, a dropped / added / swapped letter of a long word) is not a difference — a
  substituted letter is;
* a resolved identifier vouches for a title only when the words differ in spelling, never for a
  substituted word or a negation;
* the claimed first author must be one of the record's first authors;
* the claimed year may match another publication year a service reports (legacy proceedings), but
  never a digitisation year (back files put online decades later).

Every example is invented for this file (no gold-set or held-out eval item, no real DOI) unless a
comment says otherwise.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_core.config import LiteratureSection
from orange_core.literature._text import light_stem, us_spelling
from orange_core.literature.matching import (
    TITLE_THRESHOLD,
    author_overlap,
    check_candidate,
    first_author_matches,
    is_spelling_variant,
    publication_years,
    title_similarity,
    title_threshold,
    title_word_diff,
    title_words,
)
from orange_core.literature.model import Author, Work, WorkIds, merge_works
from orange_core.literature.service import (
    IssueCode,
    LiteratureService,
    LiteratureSettings,
    VerificationMethod,
)
from orange_core.literature.sources.crossref import crossref_dated_years, crossref_years, work_from_crossref
from orange_core.literature.testing import FakeLiteratureService, make_test_http
from pydantic import ValidationError

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def work(title: str, *, year: int | None = 2017, years: list[int] | None = None, **kw: Any) -> Work:
    return Work(
        ids=kw.pop("ids", WorkIds(doi="10.5555/x")),
        title=title,
        year=year,
        years=years or [],
        authors=kw.pop("authors", [Author(family="Okonkwo", given="A.")]),
        **kw,
    )


# --- content words ---------------------------------------------------------------------------


def test_light_stem_folds_plurals_and_british_isation_only() -> None:
    assert [light_stem(w) for w in ("kernels", "theories", "matrixes", "analysis", "corpus", "class")] == [
        "kernel",
        "theory",
        "matrix",
        "analysis",
        "corpus",
        "class",
    ]
    assert light_stem("normalisation") == light_stem("normalizations") == "normalization"
    assert light_stem("learning") != light_stem("learned")  # derivational endings are kept
    # -es plurals of words ending in -s / -se meet their singular
    for plural, singular in (("biases", "bias"), ("phases", "phase"), ("hypotheses", "hypothesis"),
                             ("syntheses", "synthesis"), ("databases", "database"), ("gases", "gas")):
        assert light_stem(plural) == light_stem(singular), plural


def test_british_spellings_fold_into_american_ones() -> None:
    pairs = {"colour": "color", "centre": "center", "labelled": "labeled", "unlabelled": "unlabeled",
             "modelling": "modeling", "tumour": "tumor", "grey": "gray", "analysed": "analyzed",
             "optimisation": "optimization", "catalogue": "catalog"}
    for uk, us in pairs.items():
        assert us_spelling(uk) == us, uk
    for kept in ("supervised", "revised", "denoised", "noise", "label", "model"):
        assert us_spelling(kept) == kept


def test_title_words_drop_stop_words_but_keep_negations_digits_and_letters() -> None:
    assert title_words("Sailing the Coast of Maine without Charts") == [
        "sailing", "coast", "maine", "without", "chart"
    ]
    assert title_words("Scaling ViT-7 to SE(3) meshes") == ["scaling", "vit", "7", "se", "3", "mesh"]
    assert title_words("Cheap NO<sub>2</sub> sensors") == ["cheap", "no", "2", "sensor"]
    assert title_words("Colour constancy in grey scenes") == ["color", "constancy", "gray", "scene"]


@pytest.mark.parametrize(
    ("claimed", "found", "missing", "extra"),
    [
        # one substituted content word: a different work, whatever the string similarity
        ("Sparse Gaussian Processes for Ocean Currents", "Sparse Gaussian Processes for Ocean Waves", ["current"], ["wave"]),
        ("Supervised Contrast Pretraining of Seismic Encoders", "Unsupervised Contrast Pretraining of Seismic Encoders", ["supervised"], ["unsupervised"]),
        ("Soil Moisture Retrieval with Radar", "Soil Moisture Retrieval without Radar", [], ["without"]),
        ("Benchmarks for ViT-7", "Benchmarks for ViT-8", ["7"], ["8"]),
        ("Deep Kernel Smoothing for Tide Gauges", "Kernel Smoothing for Tide Gauges", ["deep"], []),
        # a substituted letter is another word, not a typo
        ("Absorption spectra of porous thin films", "Adsorption spectra of porous thin films", ["absorption"], ["adsorption"]),
        ("Contractive penalties for sparse autoencoders", "Contrastive penalties for sparse autoencoders", ["contractive"], ["contrastive"]),
        # tolerated: case, punctuation, stop words, plurals, British spelling, compounds, acronyms
        ("Proximal gradient optimisation scheme", "Proximal Gradient Optimization Schemes", [], []),
        ("Colour constancy in natural scenes", "Color constancy in natural scenes", [], []),
        ("Learning from labelled and unlabelled spectra", "Learning from labeled and unlabeled spectra", [], []),
        ("Modelling the centre of mass of drifters", "Modeling the center of mass of drifters", [], []),
        ("Mitigating biases in ranking models", "Mitigating bias in ranking models", [], []),
        ("Pretraining of Deep Graph Encoders", "Pre-training of deep graph encoders.", [], []),
        ("A fine-tuning recipe", "A finetuning recipe", [], []),
        ("Cheap NO2 sensors", "Cheap NO<sub>2</sub> sensors", [], []),
        ("Graph Neural Operators (GNOs): Porous Media Flow", "Graph Neural Operators: Porous Media Flow", [], []),
        ("A Survey of Retrieval-Augmented Generation for Tutors", "A Survey of Retrieval-Augmented Generation (RAG) for Tutors", [], []),
    ],
)
def test_title_word_diff(claimed: str, found: str, missing: list[str], extra: list[str]) -> None:
    diff = title_word_diff(claimed, found)
    assert (diff.missing, diff.extra) == (missing, extra)
    assert diff.same is (not missing and not extra)


def test_typos_are_dropped_added_or_swapped_letters_of_long_words_and_are_reported() -> None:
    for typo in ("Graph convolutonal filters", "Graph convolutionnal filters", "Graph convoultional filters"):
        diff = title_word_diff(typo, "Graph convolutional filters")
        assert diff.same and len(diff.typos) == 1, typo
    assert title_word_diff("Graph convolutional filters", "Graph convolutional filters").typos == []
    assert not title_word_diff("Image model", "Image modal").same  # short words: never a typo
    assert not title_word_diff("Linear probes", "Linear proofs").same
    assert not title_word_diff("Dilation kernels", "Dilution kernels").same  # a substituted letter


@pytest.mark.parametrize(
    ("claimed", "found"),
    [
        # every one of these is the same title in other spelling; all passed the old 0.9 rule too
        ("Spectral normalisation", "Spectral Normalization"),
        ("Graph Neural Operators (GNOs) for Porous Media Flow at Pore Scale", "Graph Neural Operators for Porous Media Flow at Pore Scale"),
        ("Large Language Models (LLMs) as Reading Tutors", "Large Language Models as Reading Tutors"),
        ("Physics-Informed Neural Networks (PINNs) for Karst Aquifers", "Physics-Informed Neural Networks for Karst Aquifers"),
        ("Colour constancy in natural scenes", "Color constancy in natural scenes"),
        ("Learning from labelled and unlabelled spectra", "Learning from labeled and unlabeled spectra"),
        ("Modelling the centre of mass", "Modeling the center of mass"),
        ("Mitigating biases in ranking models", "Mitigating bias in ranking models"),
    ],
)
def test_spelling_variants_of_real_titles_must_pass(claimed: str, found: str) -> None:
    check = check_candidate(work(found), title=claimed)
    assert check.passed, (check.title_score, check.title_threshold, check.title_missing, check.title_extra)


def test_short_titles_need_a_higher_similarity() -> None:
    assert title_threshold("Tidal forcing") == 0.95
    assert title_threshold("Graph wavelet frames") == 0.93
    assert title_threshold("Graph Neural Operators (GNOs)") == 0.93  # the acronym is not a word
    assert title_threshold("A stochastic model of glacier calving from terrestrial laser scans") == TITLE_THRESHOLD
    assert title_similarity("Spectral normalisation", "Spectral Normalization") == 1.0


@pytest.mark.parametrize(
    ("claimed", "passes"),
    [
        ("Sailing the coast of Maine without charts", True),
        ("Sailing the Coast of Maine Without Charts.", True),
        ("Sailing the coast of Maine without chants", False),  # similarity >= 0.9, another word
        ("Sailing the coast of Maine with charts", False),  # negation dropped
        ("Sailing the coast of Maine without chartts", False),  # a doubled letter in a short word
    ],
)
def test_check_candidate_title_rule(claimed: str, passes: bool) -> None:
    found = work("Sailing the coast of Maine without charts")
    check = check_candidate(found, title=claimed)
    assert check.passed is passes
    if not passes:
        assert check.failures == ["title"] and check.title_words_differ
        assert check.title_score is not None and check.title_score >= 0.9  # the old rule would accept


def test_short_title_typo_still_fails_but_spelling_passes() -> None:
    found = work("Tidal forcing")
    assert check_candidate(found, title="Tidal forcing.").passed
    assert check_candidate(found, title="Tidal forcings").passed
    assert check_candidate(found, title="Tidal forsing").failures == ["title"]
    assert check_candidate(found, title="Tidal unforcing").failures == ["title"]


def test_cjk_titles_are_compared_character_by_character() -> None:
    real = work("面向城市道路的动态交通流预测方法综述")
    # CJK function words do not count: 的 / 与 / 和 dropped or added
    assert check_candidate(real, title="面向城市道路动态交通流预测方法综述").passed
    # one substituted character is another work (动态 dynamic → 静态 static), like a substituted word
    flipped = check_candidate(real, title="面向城市道路的静态交通流预测方法综述")
    assert flipped.failures == ["title"] and flipped.title_missing == ["静"] and flipped.title_extra == ["动"]
    assert flipped.title_score is not None and flipped.title_score >= 0.9  # the old rule would accept
    # a dropped content word (方法 method) is a difference, as it is in English titles
    assert check_candidate(real, title="面向城市道路的动态交通流预测综述").failures == ["title"]
    # long CJK titles use the long-title threshold (one token per character)
    assert title_threshold("面向城市道路的动态交通流预测方法综述") == TITLE_THRESHOLD
    # mixed titles: the Latin acronym is a word of its own
    assert "gan" in title_words("生成式对抗网络GAN的研究进展")


def test_spelling_variants_never_include_another_word_or_a_negation() -> None:
    assert is_spelling_variant("learned", "learning")
    assert is_spelling_variant("lerning", "learning")  # a dropped letter, any length >= 4
    assert is_spelling_variant("ueber", "uber")
    assert not is_spelling_variant("image", "video")
    assert not is_spelling_variant("structured", "selective")
    assert not is_spelling_variant("entscheidbare", "unentscheidbare")
    assert not is_spelling_variant("symmetric", "asymmetric")
    assert not is_spelling_variant("model", "modal")  # a substituted letter
    assert not is_spelling_variant("current", "wave")


# --- authors -----------------------------------------------------------------------------------

TEAM = [Author(family="Okonkwo", given="Adaeze"), Author(family="Lindqvist", given="Per"),
        Author(family="Moreau", given="Chloé"), Author(family="Sato", given="Ren")]


def test_the_claimed_first_author_must_be_among_the_first_two() -> None:
    w = work("Ice shelf melt from sparse moorings", authors=TEAM)
    assert check_candidate(w, authors=["A. Okonkwo", "P. Lindqvist"]).passed
    assert check_candidate(w, authors=["Per Lindqvist", "Adaeze Okonkwo"]).passed  # equal contribution
    # a plausible colleague in front of two real co-authors: 50 % overlap, but not the paper's authors
    swapped = check_candidate(w, authors=["Jonas Weber", "Chloé Moreau", "Ren Sato"])
    assert swapped.failures == ["authors"] and swapped.first_author is False
    assert swapped.author_overlap is not None and swapped.author_overlap >= 0.5
    assert check_candidate(w, authors=["Ren Sato"]).failures == ["authors"]  # a later author alone
    assert first_author_matches(["et al."], TEAM) is None


def test_one_letter_surnames_read_both_ways() -> None:
    authors = [Author(family="Q", given="Lan"), Author(family="Haddad", given="Samir")]
    assert author_overlap(["Lan Q", "Samir Haddad"], authors) == 1.0
    assert first_author_matches(["Lan Q", "Samir Haddad"], authors) is True
    assert author_overlap(["Haddad S"], authors) == 1.0  # "Surname Initial" still works


def test_cjk_full_names_stored_next_to_their_romanisation_match() -> None:
    crossref_style = [Author(given="张晓东", family="Zhang Xiaodong"), Author(given="陈静", family="Chen Jing")]
    openalex_style = [Author.parse("张晓东 Zhang Xiaodong"), Author.parse("陈静 Chen Jing")]
    for authors in (crossref_style, openalex_style):
        w = work("城市热岛效应的遥感监测", authors=authors)
        check = check_candidate(w, authors=["张晓东", "陈静"])
        assert check.passed and check.author_overlap == 1.0, authors
    split = [Author(family="张", given="晓东")]
    assert author_overlap(["张晓东"], split) == 1.0
    assert author_overlap(["陈晓东"], crossref_style) == 0.0  # another name


# --- years -------------------------------------------------------------------------------------


def test_year_matching_another_publication_year_passes_with_a_discrepancy() -> None:
    legacy = work("Swarm foraging", year=1996, years=[1996, 1997], dated_years=[1996])
    ok = check_candidate(legacy, year=1998)  # within 1 of 1997 (proceedings volume)
    assert ok.passed and ok.year_discrepancy and ok.years == [1996, 1997]
    exact = check_candidate(legacy, year=1996)
    assert exact.passed and not exact.year_discrepancy
    assert check_candidate(legacy, year=1990).failures == ["year"]
    assert check_candidate(work("X", year=None), year=1990).unchecked == ["year"]


def test_digitisation_years_are_never_accepted() -> None:
    """A service year more than MAX_YEAR_SPREAD after the earliest dated year (a registry's print /
    issued / event year) is a digitisation date: the claimed year must match the publication."""
    # OpenAlex (preferred, first) gives the scan year of 1996 proceedings
    merged = merge_works([
        work("Swarm foraging", year=2004, years=[2004], sources_seen=["openalex"]),
        work("Swarm foraging", year=1996, years=[1996], dated_years=[1996], sources_seen=["crossref"]),
    ])
    assert merged.year == 2004 and merged.years == [1996, 2004] and merged.dated_years == [1996]
    assert publication_years(merged) == (1996, [1996])
    right = check_candidate(merged, year=1996)
    assert right.passed and right.year_discrepancy  # the record's own year is the scan's: a warning
    wrong = check_candidate(merged, year=2004)
    assert wrong.failures == ["year"] and wrong.year_delta == 1996 - 2004
    # earlier years (a preprint, online first) stay acceptable
    preprint = merge_works([
        work("Kernel ridge tides", year=2016, years=[2016], sources_seen=["arxiv"]),
        work("Kernel ridge tides", year=2019, years=[2019], dated_years=[2019], sources_seen=["dblp"]),
    ])
    assert check_candidate(preprint, year=2016).passed and check_candidate(preprint, year=2019).passed
    assert check_candidate(preprint, year=2023).failures == ["year"]


def test_a_doi_registration_year_never_becomes_a_publication_year() -> None:
    weak = work_from_crossref(  # no publication date at all: the registration date is display-only
        {"DOI": "10.5555/weak.1", "title": ["Coastal radar"], "created": {"date-parts": [[2009]]}},
        retrieved_at=NOW,
    )
    assert weak is not None and weak.year == 2009 and weak.years == [] and weak.dated_years == []
    merged = merge_works([work("Coastal radar", year=1994, years=[1994], sources_seen=["openalex"]), weak])
    assert merged.years == [1994]
    assert check_candidate(merged, year=2009).failures == ["year"]


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        # legacy proceedings: no issued date; the event / proceedings name carries the year
        (
            {
                "issued": {"date-parts": [[None]]},
                "created": {"date-parts": [[2003, 11, 19]]},
                "event": {"name": "WCNN'96 - World Congress on Neural Networks", "acronym": "WCNN-96"},
                "container-title": ["Proceedings of WCNN'96"],
                "type": "proceedings-article",
            },
            (1996, [1996]),
        ),
        (
            {"type": "proceedings-article", "container-title": ["2018 IEEE Workshop on Signal Things"],
             "issued": {"date-parts": [[2019, 1]]}},
            (2019, [2018, 2019]),
        ),
        # online first, then the print issue two years later: both are publication years
        (
            {"issued": {"date-parts": [[2019, 6]]}, "published-print": {"date-parts": [[2021, 3]]},
             "published-online": {"date-parts": [[2019, 6, 2]]}},
            (2019, [2019, 2021]),
        ),
        # back files: a journal article of 1952 put online in 2011 (Wiley / OUP shape) and an LNCS
        # chapter of 1998 online in 2006 — the online date is the digitisation, not a publication year
        (
            {"type": "journal-article", "issued": {"date-parts": [[1952, 3]]},
             "published-print": {"date-parts": [[1952, 3]]}, "published-online": {"date-parts": [[2011, 1, 12]]},
             "created": {"date-parts": [[2011, 1, 12]]}},
            (1952, [1952]),
        ),
        (
            {"type": "book-chapter", "issued": {"date-parts": [[1998]]},
             "published-online": {"date-parts": [[2006, 5, 26]]}, "created": {"date-parts": [[2006, 5, 26]]}},
            (1998, [1998]),
        ),
        # a journal's name is not a date; DOI registration is only a last resort, never a publication year
        ({"type": "journal-article", "container-title": ["Physics 2000"], "created": {"date-parts": [[2003]]}}, (2003, [])),
        ({"event": {"name": "Workshop '31"}, "created": {"date-parts": [[2024]]}}, (1931, [1931])),
    ],
)
def test_crossref_years(msg: dict[str, Any], expected: tuple[int | None, list[int]]) -> None:
    assert crossref_years(msg, now=NOW) == expected


def test_crossref_dated_years_exclude_preprint_postings() -> None:
    posted = {"type": "posted-content", "posted": {"date-parts": [[2020, 4]]}, "issued": {"date-parts": [[2020, 4]]}}
    assert crossref_dated_years(posted, now=NOW) == (2020, [2020], [])
    article = {"type": "journal-article", "issued": {"date-parts": [[2021]]}}
    assert crossref_dated_years(article, now=NOW) == (2021, [2021], [2021])


def test_crossref_work_carries_its_years() -> None:
    w = work_from_crossref(
        {"DOI": "10.5555/x.1", "title": ["Swarms"], "issued": {"date-parts": [[None]]},
         "event": {"name": "WCNN'96"}, "created": {"date-parts": [[2003]]}},
        retrieved_at=NOW,
    )
    assert w is not None and w.year == 1996 and w.years == [1996] and w.dated_years == [1996]


# --- the service -------------------------------------------------------------------------------

FORAGERS = [Author(family="Achterberg", given="M."), Author(family="Kowalczyk", given="T.")]


def _legacy_records() -> list[Work]:
    doi = WorkIds(doi="10.5555/wcnn.1996.0042")
    return [
        Work(ids=doi, title="Swarm foraging in recurrent networks", authors=FORAGERS, year=2004, years=[2004],
             sources_seen=["openalex"]),
        Work(ids=doi, title="Swarm foraging in recurrent networks", authors=FORAGERS, year=1996, years=[1996],
             dated_years=[1996], sources_seen=["crossref"]),
    ]


async def test_doi_reference_of_a_scanned_proceedings_paper() -> None:
    svc = FakeLiteratureService(_legacy_records())
    r = await svc.verify_reference(
        title="Swarm foraging in recurrent networks", doi="10.5555/WCNN.1996.0042", authors=["M. Achterberg"], year=1996
    )
    assert r.verified and r.work is not None and r.work.years == [1996, 2004]
    assert [(i.code, i.blocking) for i in r.issues] == [(IssueCode.YEAR_DISCREPANCY, False)]
    assert r.issues[0].details == {"claimed": 1996, "found": 2004, "years": "1996"}
    assert "1996" in r.issues[0].message("en")
    # the other services' records were consulted (and logged) only because the first year failed
    assert any(q.source == "crossref" and q.query == "doi:10.5555/wcnn.1996.0042" for q in r.lookups)
    # the scan year itself, and a year far off, are rejected
    for claimed in (2004, 1985):
        wrong = await svc.verify_reference(doi="10.5555/WCNN.1996.0042", authors=["Achterberg"], year=claimed)
        assert not wrong.verified and [i.code for i in wrong.issues] == [IssueCode.YEAR_MISMATCH], claimed
        assert wrong.issues[0].details["found"] == 1996


async def test_matching_year_needs_no_extra_lookups() -> None:
    svc = FakeLiteratureService([_legacy_records()[1]])
    r = await svc.verify_reference(doi="10.5555/WCNN.1996.0042", year=1996)
    assert r.verified and r.issues == []
    services = {"openalex", "crossref", "arxiv", "dblp"}
    assert [q.source for q in r.lookups if q.source in services] == ["openalex", "crossref"]


TIDES = Work(
    ids=WorkIds(doi="10.5555/tides.2019.7"),
    title="Learned harmonic models of estuary tides",
    authors=[Author(family="Okonkwo", given="Adaeze"), Author(family="Lindqvist", given="Per")],
    year=2019,
    years=[2019],
    dated_years=[2019],
    sources_seen=["crossref"],
)


async def test_title_lookup_never_accepts_a_one_word_change() -> None:
    svc = FakeLiteratureService([TIDES])
    r = await svc.verify_reference(title="Learned harmonic models of lagoon tides", authors=["Adaeze Okonkwo"], year=2019)
    assert not r.exists and not r.verified
    assert r.issues[-1].code is IssueCode.NOT_FOUND
    ok = await svc.verify_reference(title="Learned Harmonic Models of Estuary Tides", authors=["Okonkwo"], year=2019)
    assert ok.verified


async def test_a_resolved_identifier_never_vouches_for_a_changed_word() -> None:
    """A real DOI with a slightly changed title is a common shape of a fabricated citation: a substituted
    word, a negation or an added word stays a blocking ``title_mismatch`` even with matching authors and
    year."""
    svc = FakeLiteratureService([TIDES])
    good = {"doi": "10.5555/TIDES.2019.7", "authors": ["A. Okonkwo", "P. Lindqvist"], "year": 2019}
    for claimed in (
        "Learned harmonic models of lagoon tides",  # substituted word
        "Unlearned harmonic models of estuary tides",  # negation
        "Learned harmonic models of estuary tides and surges",  # added words
    ):
        bad = await svc.verify_reference(title=claimed, **good)
        assert not bad.verified, claimed
        [issue] = [i for i in bad.issues if i.code is IssueCode.TITLE_MISMATCH]
        assert issue.blocking and issue.details["found"] == TIDES.title, claimed
    sub = await svc.verify_reference(title="Learned harmonic models of lagoon tides", **good)
    assert sub.issues[0].details["missing"] == "lagoon" and sub.issues[0].details["extra"] == "estuary"


async def test_a_resolved_identifier_vouches_for_spelling_only() -> None:
    svc = FakeLiteratureService([TIDES])
    good = {"doi": "10.5555/TIDES.2019.7", "authors": ["A. Okonkwo"], "year": 2019}
    for claimed, missing, extra in (
        ("Learning harmonic models of estuary tides", "learning", "learned"),  # inflection
        ("Learned harmonic modls of estuary tides", "modl", "model"),  # a dropped letter, short word
    ):
        r = await svc.verify_reference(title=claimed, **good)
        assert r.verified and r.method is VerificationMethod.DOI, claimed
        [issue] = r.issues
        assert issue.code is IssueCode.TITLE_VARIANT and not issue.blocking
        assert (issue.details["missing"], issue.details["extra"]) == (missing, extra)
        assert TIDES.title in issue.message("en") and TIDES.title in issue.message("zh-CN")
    # without the authors, or with a wrong year, the variant is not vouched for
    for kw in ({"year": 2019}, {"authors": ["A. Okonkwo"], "year": 2012}):
        bad = await svc.verify_reference(title="Learning harmonic models of estuary tides", doi=good["doi"], **kw)
        assert not bad.verified and any(i.code is IssueCode.TITLE_MISMATCH and i.blocking for i in bad.issues), kw


async def test_a_tolerated_typo_is_a_warning_not_silent() -> None:
    long_title = TIDES.model_copy(update={"title": "Learned harmonic decompositions of estuary tides"})
    svc = FakeLiteratureService([long_title])
    r = await svc.verify_reference(title="Learned harmonic decompositons of estuary tides", authors=["Okonkwo"], year=2019)
    assert r.verified
    assert [(i.code, i.blocking) for i in r.issues] == [(IssueCode.TITLE_VARIANT, False)]
    assert r.issues[0].details["missing"] == "decompositon"


async def test_a_swapped_first_author_is_rejected_on_both_paths() -> None:
    svc = FakeLiteratureService([TIDES.model_copy(update={"authors": TEAM})])
    swapped = ["Jonas Weber", "Chloé Moreau", "Ren Sato"]
    by_doi = await svc.verify_reference(doi="10.5555/TIDES.2019.7", authors=swapped, year=2019)
    assert not by_doi.verified
    [issue] = by_doi.issues
    assert issue.code is IssueCode.AUTHOR_MISMATCH and issue.details["first"] == "no"
    assert "first" in issue.message("en")
    by_title = await svc.verify_reference(title=TIDES.title, authors=swapped, year=2019)
    assert not by_title.exists and by_title.issues[-1].code is IssueCode.NOT_FOUND


async def test_cjk_reference_with_romanised_author_records_verifies() -> None:
    cn = Work(ids=WorkIds(doi="10.5555/cn.2022.15"), title="城市热岛效应的遥感监测方法综述",
              authors=[Author(given="张晓东", family="Zhang Xiaodong"), Author(given="陈静", family="Chen Jing")],
              year=2022, years=[2022], dated_years=[2022], sources_seen=["crossref"])
    svc = FakeLiteratureService([cn])
    for kw in ({"doi": "10.5555/CN.2022.15"}, {}):
        r = await svc.verify_reference(title="城市热岛效应遥感监测方法综述", authors=["张晓东", "陈静"], year=2022, **kw)
        assert r.verified, (kw, r.issues)


async def test_a_doi_of_another_registry_is_unverifiable_even_with_a_title() -> None:
    svc = FakeLiteratureService([], registries={"10.5555/jalc.77": "JaLC"})
    r = await svc.verify_reference(title="An unindexed survey", doi="10.5555/JALC.77", authors=["Sato"], year=2020)
    assert not r.verified and not r.exists
    assert [i.code for i in r.issues] == [IssueCode.UNVERIFIABLE_REGISTRY]  # no title not_found either


@respx.mock
async def test_title_lookup_candidate_dated_by_another_service(tmp_path: Path) -> None:
    """A title lookup whose candidate matches title and authors but not the year asks the other
    services for the same DOI before giving up (here: Crossref knows the conference year)."""
    respx.get("https://api.crossref.org/works").mock(
        return_value=httpx.Response(200, json={"status": "ok", "message": {"items": []}})
    )
    oa_record = {
        "id": "https://openalex.org/W1",
        "doi": "https://doi.org/10.5555/wcnn.1996.0042",
        "title": "Swarm foraging in recurrent networks",
        "publication_year": 2004,
        "type": "article",
        "authorships": [{"author": {"display_name": "M. Achterberg"}}, {"author": {"display_name": "T. Kowalczyk"}}],
    }
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"meta": {"count": 1}, "results": [oa_record]})
    )
    respx.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(200, json=oa_record))
    cr_msg = {
        "DOI": "10.5555/WCNN.1996.0042",
        "title": ["Swarm foraging in recurrent networks"],
        "author": [{"family": "Achterberg", "given": "M."}],
        "issued": {"date-parts": [[None]]},
        "event": {"name": "WCNN'96"},
        "type": "proceedings-article",
    }
    respx.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(
        return_value=httpx.Response(200, json={"status": "ok", "message": cr_msg})
    )
    svc = LiteratureService(make_test_http(tmp_path, max_retries=0), LiteratureSection(sources=["crossref", "openalex"]))
    r = await svc.verify_reference(title="Swarm foraging in recurrent networks", authors=["Achterberg"], year=1996)
    assert r.verified and r.method is VerificationMethod.OPENALEX
    assert [i.code for i in r.issues] == [IssueCode.YEAR_DISCREPANCY]
    assert r.work is not None and r.work.years == [1996, 2004] and r.work.dated_years == [1996]


# --- settings ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [(True, True), ("true", True), ("Yes", True), (1, True),
                                                 (False, False), ("false", False), ("0", False)])
def test_dblp_keyword_search_setting_accepts_strings(value: Any, expected: bool) -> None:
    section = LiteratureSection.model_validate({"dblp_keyword_search": value})
    assert LiteratureSettings.resolve(section).dblp_keyword_search is expected


def test_dblp_keyword_search_default_is_off() -> None:
    assert LiteratureSettings.resolve(LiteratureSection()).dblp_keyword_search is False


@pytest.mark.parametrize("value", ["maybe", None])
def test_unreadable_dblp_keyword_search_setting_is_rejected(value: Any) -> None:
    # declared config field: a bad value is a config error at load time, like every other key
    with pytest.raises(ValidationError):
        LiteratureSection.model_validate({"dblp_keyword_search": value})
