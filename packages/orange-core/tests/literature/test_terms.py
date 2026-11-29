"""Abstract profiles (``orange_core.literature.terms``): what the local ordering reads of an abstract, and
the stored form that replaces an abstract in a sanitised eval fixture. Texts and cards are invented."""

from __future__ import annotations

import json
import math

import pytest
from orange_core.literature.model import Work, WorkIds, merge_works
from orange_core.literature.rerank import (
    has_abstract,
    idea_terms,
    permute_by_text,
    query_vocabulary,
    score_works,
)
from orange_core.literature.sources.arxiv import parse_atom
from orange_core.literature.sources.crossref import work_from_crossref
from orange_core.literature.sources.openalex import work_from_openalex
from orange_core.literature.terms import (
    MAX_PROFILE_LENGTH,
    MAX_PROFILE_TERMS,
    MAX_PROFILE_WORDS,
    PROFILE_FIELD,
    PROFILE_NAMESPACE,
    PROFILE_VERSION,
    AbstractProfile,
    new_salt,
    term_key,
    text_terms,
    with_pairs,
)

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "problem": "Optical satellites miss kelp canopies under cloud cover.",
    "method": "Train a segmentation network on Sentinel-1 backscatter with Landsat labels.",
}
ABSTRACT = (
    "We map floating kelp canopies from Sentinel-1 synthetic aperture radar backscatter; a segmentation "
    "network trained with Landsat labels separates kelp from open water, and the lighthouse keeper's "
    "zebrafish never appear in the card."
)
SALT = "0123456789abcdef0123456789abcdef"


def _work(n: int, title: str, abstract: str | None = None, profile: AbstractProfile | None = None) -> Work:
    return Work(ids=WorkIds(doi=f"10.1000/t{n}"), title=title, abstract=abstract, abstract_profile=profile,
                year=2020, sources_seen=["openalex"])


def _stored(text: str, vocabulary: frozenset[str] | None = None) -> AbstractProfile:
    profile = AbstractProfile.from_text(text, salt=SALT, vocabulary=vocabulary or query_vocabulary(CARD))
    assert profile is not None
    return profile


def test_a_profile_counts_the_ordering_terms_of_the_text() -> None:
    profile = AbstractProfile.from_text(ABSTRACT)
    assert profile is not None and profile.salt is None
    unigrams = text_terms(ABSTRACT)
    assert profile.length == len(with_pairs(unigrams)) == 2 * len(unigrams) - 1
    assert profile.words == len(ABSTRACT.split())
    assert profile.count("kelp") == 2 and profile.count("kelp canopy") == 1  # plural folded, pair kept
    assert profile.count("absent") == 0
    assert AbstractProfile.from_text("") is None and AbstractProfile.from_text("   ") is None


def test_a_stored_profile_keeps_only_vocabulary_terms_under_salted_hashes() -> None:
    profile = _stored(ABSTRACT)
    assert profile.salt == SALT and all(len(k) == 12 for k in profile.counts)
    # only card terms are kept: no private word, no adjacent pair outside the card
    for word in ("zebrafish", "lighthouse", "keeper", "floating kelp", "open water"):
        assert term_key(SALT, word) not in profile.counts and profile.count(word) == 0, word
    full = AbstractProfile.from_text(ABSTRACT)
    assert full is not None
    for term in query_vocabulary(CARD):
        assert profile.count(term) == full.count(term), term
    assert (profile.length, profile.words) == (full.length, full.words)
    # another salt gives other keys; the same salt the same keys
    assert term_key(SALT, "kelp") == term_key(SALT, "kelp") != term_key(new_salt(), "kelp")
    assert len(new_salt()) == 32


def test_the_payload_round_trip_and_what_is_refused() -> None:
    profile = _stored(ABSTRACT)
    payload = profile.to_payload()
    assert set(payload) == {"v", "salt", "words", "length", "counts"} and payload["v"] == PROFILE_VERSION
    assert AbstractProfile.from_payload(json.loads(json.dumps(payload))) == profile
    with pytest.raises(ValueError, match="salted"):
        AbstractProfile.from_text(ABSTRACT).to_payload()  # type: ignore[union-attr]
    refused = [
        None,
        "text",
        {**payload, "v": PROFILE_VERSION + 1},  # another tokeniser
        {**payload, "salt": None},  # unhashed keys must never be stored
        {**payload, "salt": "UPPER-CASE"},
        {**payload, "counts": {"kelp": 2}},  # a plain word as key
        {**payload, "counts": {"0123456789ab": True}},
        {**payload, "counts": {"0123456789ab": 0}},
        {**payload, "words": -1},
        {**payload, "extra": 1},
        {**payload, "counts": {f"{i:012x}": 1 for i in range(MAX_PROFILE_TERMS + 1)}},
    ]
    for value in refused:
        assert AbstractProfile.from_payload(value) is None, value


def test_a_stored_profile_ranks_exactly_like_the_text() -> None:
    texts = [
        ABSTRACT,
        "A regional report on kelp canopy mapping with backscatter measurements from boats and aircraft, "
        "budgets and staffing; the report covers twelve regions and four seasons of field work.",
        "We use radar methods for portfolio risk in equity markets and bond pricing across many years "
        "of daily data from several exchanges and two crises.",
    ]
    titles = ["Mapping kelp with radar", "Kelp canopy report", "A radar study in finance"]
    live = [_work(i, t, a) for i, (t, a) in enumerate(zip(titles, texts, strict=True))]
    replay = [_work(i, t, profile=_stored(a)) for i, (t, a) in enumerate(zip(titles, texts, strict=True))]
    no_abstract = _work(9, "Kelp canopy radar backscatter segmentation")
    assert score_works([*live, no_abstract], CARD) == score_works([*replay, no_abstract], CARD)
    assert [has_abstract(w) for w in live] == [has_abstract(w) for w in replay] == [True, True, True]
    assert permute_by_text([*live, no_abstract], CARD, keep_place=[3]) == permute_by_text(
        [*replay, no_abstract], CARD, keep_place=[3]
    )
    # a profile of a stub (fewer than MIN_ABSTRACT_WORDS words) is no abstract, like the stub itself
    stub = "Kelp maps."
    assert has_abstract(_work(5, "T", stub)) is has_abstract(_work(5, "T", profile=_stored(stub))) is False


def test_a_profile_without_the_card_terms_is_not_exact() -> None:
    """The ordering is exact only over the profile's vocabulary: a card term it did not keep counts 0."""
    narrow = _stored(ABSTRACT, vocabulary=frozenset({"kelp"}))
    assert narrow.count("kelp") == 2 and narrow.count("backscatter") == 0
    assert "backscatter" in idea_terms(CARD)


def test_the_text_wins_and_a_merge_keeps_the_preferred_records_abstract() -> None:
    profile = _stored(ABSTRACT)
    both = _work(1, "T", ABSTRACT, profile)
    assert both.text_profile == AbstractProfile.from_text(ABSTRACT)
    openalex = _work(1, "Mapping kelp", profile=profile)
    arxiv = Work(ids=WorkIds(doi="10.1000/t1", arxiv="2101.00001"), title="Mapping kelp",
                 abstract="An arXiv abstract with other words entirely, long enough to count as one here.",
                 sources_seen=["arxiv"])
    merged = merge_works([arxiv, openalex])
    # OpenAlex is preferred: its profile stands in for its abstract (a live run took OpenAlex's text)
    assert merged.abstract is None and merged.abstract_profile == profile
    plain = merge_works([arxiv, _work(1, "Mapping kelp")])
    assert plain.abstract == arxiv.abstract and plain.abstract_profile is None


def test_the_connectors_read_a_stored_profile_from_the_record() -> None:
    payload = _stored(ABSTRACT).to_payload()
    oa = work_from_openalex({"id": "https://openalex.org/W1", "title": "T", "abstract_inverted_index": None,
                             PROFILE_FIELD: payload})
    assert oa is not None and oa.abstract is None and oa.abstract_profile == _stored(ABSTRACT)
    cr = work_from_crossref({"DOI": "10.1000/x", "title": ["T"], PROFILE_FIELD: payload})
    assert cr is not None and cr.abstract_profile == _stored(ABSTRACT)
    body = json.dumps(payload).replace("&", "&amp;").replace("<", "&lt;")
    atom = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2101.00001v1</id>'
        f'<title>T</title><summary></summary><orange:{PROFILE_FIELD} xmlns:orange="{PROFILE_NAMESPACE}">'
        f"{body}</orange:{PROFILE_FIELD}></entry></feed>"
    )
    [ax], _ = parse_atom(atom)
    assert ax.abstract is None and ax.abstract_profile == _stored(ABSTRACT)
    broken = atom.replace(body, "{not json")
    assert parse_atom(broken)[0][0].abstract_profile is None
    # no service sends a profile: a live record without one has none
    assert work_from_openalex({"id": "https://openalex.org/W2", "title": "T"}).abstract_profile is None  # type: ignore[union-attr]


def test_a_stored_profile_can_do_no_more_than_an_abstract() -> None:
    """A record of a live response may carry ``orange_abstract_profile`` (the connectors read it for the
    fixture replay): a length or word count no abstract has, or more counted occurrences than terms, is
    refused (the record counts as one without abstract) — a length of 10**400 made the ordering raise
    ``OverflowError``, one of 10**15 switched off the length normalisation of every other work."""
    payload = _stored(ABSTRACT).to_payload()
    one_key = next(iter(payload["counts"]))
    for value in (
        {**payload, "length": 10**400},
        {**payload, "length": 10**15},
        {**payload, "length": MAX_PROFILE_LENGTH + 1},
        {**payload, "words": MAX_PROFILE_WORDS + 1},
        {**payload, "length": True},
        {**payload, "length": sum(payload["counts"].values()) - 1},  # more occurrences than terms
        {**payload, "counts": {**payload["counts"], one_key: 10**400}},
    ):
        assert AbstractProfile.from_payload(value) is None, {k: v for k, v in value.items() if k != "counts"}
    assert AbstractProfile.from_payload({**payload, "length": MAX_PROFILE_LENGTH}) is not None
    # through a connector: the ordering is computed, and the hostile record counts as one without abstract
    hostile = work_from_openalex({"id": "https://openalex.org/W8", "title": "Kelp canopy radar",
                                  "abstract_inverted_index": None, PROFILE_FIELD: {**payload, "length": 10**400}})
    assert hostile is not None and hostile.abstract_profile is None and not has_abstract(hostile)
    others = [_work(1, "Mapping kelp with radar", ABSTRACT), _work(2, "A radar study in finance", "We use radar.")]
    scores = score_works([*others, hostile], CARD)  # raised OverflowError before
    assert all(math.isfinite(x) for x in scores) and scores[0] > scores[1]
